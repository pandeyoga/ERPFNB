"""Impor Cerdas — target data selain penjualan & mutasi bank.

Target: master item, supplier, pelanggan AR, pembelian historis, hasil opname, saldo awal migrasi (GL / hutang / piutang /
stok) dan budget. Alurnya sama dengan penjualan: kolom dipetakan dari NAMA + ISI (mapping.py), nilai referensi
(toko, supplier, item, akun) dicocokkan otomatis dengan kemiripan nama/kode dan bisa dikoreksi (value_maps), pratinjau per
baris berstatus (baru / ubah / mirip / duplikat / galat) → commit lewat aturan layanan yang ada → rollback.

Opsi batch (options): opening_date (saldo awal; default akhir bulan lalu), post_gl (saldo awal → jurnal, default true),
purchase_mode ("riwayat" = simpan riwayat harga & analisis tanpa stok/GL | "posting" = buat GR sungguhan),
outlet_id (default toko bila file tanpa kolom toko), similar_action ("lewati" | "baru") untuk nama mirip.
"""
from __future__ import annotations

import re
import uuid
from decimal import Decimal
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Optional

from core.db import get_db
from core.enums import ArStatus  # L-40 (E-64): AR batal = cancelled (bukan void)
from core.clock import today_local
from core.exceptions import ConflictError, ValidationError
from core.money import HALF_UP, cents_to_float, dual, sum_cents, to_cents
from core.tx import run_in_transaction, tx_active
from models.ar import ZERO_SEN as AR_ZERO_SEN
from services._money.spec import mark

_AP_ZERO = ("ppn_amount", "dpp_amount", "debit_note_amount", "refunded_amount")   # zero_default `ap_ledgers` (F2)
from pymongo.errors import BulkWriteError, DuplicateKeyError
from utils.invoice_no import AP_ACTIVE_STATUSES, normalize_invoice_no

from . import mapping as mp
from .parsing import clean_text, is_blank, parse_date, parse_number
from core.clock import now_iso as _now

PREVIEW = 200
PERMS = {"items": ("admin.master_data.manage",), "vendors": ("admin.master_data.manage",), "customers": ("finance.ar.create", "admin.master_data.manage"),
         "purchases": ("procurement.po.create", "procurement.gr.create"), "opname": ("inventory.opname.start",),
         "opening_gl": ("finance.journal_entry.create",), "opening_ap": ("finance.journal_entry.create",),
         "opening_ar": ("finance.journal_entry.create", "finance.ar.create"), "opening_stock": ("inventory.adjustment.create", "finance.journal_entry.create"),
         "budget": ("finance.budget.create",)}
UNIT_ALIASES = {"gram": "g", "gr": "g", "grm": "g", "kilogram": "kg", "kilo": "kg", "liter": "l", "litre": "l", "lt": "l", "ltr": "l",
                "mililiter": "ml", "pieces": "pcs", "piece": "pcs", "pc": "pcs", "buah": "pcs", "bh": "pcs", "biji": "pcs", "butir": "pcs",
                "botol": "btl", "bottle": "btl", "kaleng": "klg", "bungkus": "pack", "pak": "pack", "pck": "pack", "karton": "dus", "box": "dus"}


def _rp(v: float) -> str:
    return f"Rp {v:,.0f}".replace(",", ".")


def _unit(u: Any) -> Optional[str]:
    s = clean_text(u).lower().strip(". ")
    return UNIT_ALIASES.get(s, s) or None


def _s(v: Any) -> int:
    """Nominal berkas impor (rupiah) → integer sen, HALF_UP sekali di batas (ADR-0012); kosong = 0."""
    return to_cents(v or 0, rounding=HALF_UP)


def _line_sen(r: dict, k: str) -> int:
    """Nominal baris: kolom nominal bila terisi, selain itu qty × harga satuan dibulatkan ke sen (HALF_UP)."""
    if r.get(k):
        return _s(r.get(k))
    return _s(Decimal(str(r.get("qty") or 0)) * Decimal(str(r.get("unit_cost") or 0)))


def _key(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", clean_text(s).lower())


def party_import_key(party_id: Optional[str], invoice_no: Any, inv_date: Optional[str], amount: Any) -> str:
    """Kunci alami saldo awal hutang/piutang (L-10 / R4-37): pihak + no. invoice ternormalisasi; tanpa nomor invoice →
    pihak + tanggal + nominal (dulu piutang tanpa nomor mendapat nomor acak OB-xxxx → impor ulang = ganda)."""
    norm = normalize_invoice_no(invoice_no)
    if norm:
        return f"{party_id}|inv:{norm}"
    try:
        # money-ok: teks kunci idempotensi — format & pembulatan harus sama dengan kunci tersimpan (bukan aritmetika)
        amt = f"{round(float(amount or 0), 2):.2f}"
    except (TypeError, ValueError):
        amt = str(amount)
    return f"{party_id}|{inv_date or ''}|{amt}"


def stock_import_key(outlet_id: Optional[str], item_id: Optional[str], d: str, batch_no: Optional[str] = None,
                     expiry_date: Optional[str] = None) -> str:
    """Kunci alami saldo awal stok: toko + item + tanggal saldo awal (+ batch & kedaluwarsa bila baris per batch —
    ADR-0013: satu item terlacak boleh beberapa baris, satu per batch)."""
    base = f"{outlet_id}|{item_id}|{d}"
    if not (batch_no or expiry_date):
        return base
    from services._inventory.batches import batch_key
    return f"{base}|{batch_key(batch_no, expiry_date)}"


def _stock_batch(r: dict) -> tuple[Optional[str], Optional[str]]:
    """(nomor batch, kedaluwarsa) baris saldo awal stok, dinormalisasi (format salah → ValidationError)."""
    from services._inventory.batches import norm_batch_no, norm_expiry
    return norm_batch_no(r.get("batch_no")), norm_expiry(r.get("expiry_date"))


def _need(user: dict, target: str) -> None:
    perms = set(user.get("permissions") or [])
    if "*" in perms:
        return
    if not any(p in perms for p in PERMS[target]):
        from core.exceptions import ForbiddenError
        raise ForbiddenError(f"Impor {mp.TARGET_LABELS[target]} butuh izin: {' / '.join(PERMS[target])}")


# ───────────────────────────── ekstraksi ─────────────────────────────

NUMERIC = {"cost", "min_stock", "qty", "unit_cost", "total", "counted_qty", "debit", "credit", "balance", "amount", "credit_limit",
           "payment_terms_days"}
DATES = {"date", "due_date", "expiry_date"}


def extract(prof: dict, fields: dict[str, int], order: str, yh: int, decimal: str, opts: dict) -> dict:
    tbl = prof["table"]
    rows, issues = [], []
    for ri, r in enumerate(tbl.rows):
        if all(is_blank(c) for c in r):
            continue
        rec: dict[str, Any] = {"_row": tbl.header_row + 1 + ri + 1}
        for f, ci in fields.items():
            v = r[ci] if ci < len(r) else None
            if f in NUMERIC:
                rec[f] = parse_number(v, decimal=decimal) if not is_blank(v) else None
            elif f in DATES:
                d = parse_date(v, order=order, year_hint=yh) if not is_blank(v) else None
                rec[f] = d.isoformat() if isinstance(d, (date, datetime)) else None
            elif f == "period":
                d = parse_date(v, order=order, year_hint=yh) if not is_blank(v) else None
                m = re.search(r"(20\d{2})[-/.](\d{1,2})", clean_text(v))
                rec[f] = d.strftime("%Y-%m") if isinstance(d, (date, datetime)) else (f"{m.group(1)}-{int(m.group(2)):02d}" if m else None)
            else:
                rec[f] = clean_text(v) or None
        if len([k for k in rec if k != "_row" and rec[k] not in (None, "")]) == 0:
            continue
        rows.append(rec)
    if not rows:
        issues.append({"level": "error", "pesan": "Tidak ada baris data yang terbaca"})
    return {"records": rows, "issues": issues, "date_order": order, "decimal": decimal}


# ───────────────────────────── referensi ─────────────────────────────

class Refs:
    """Pencocokan nama/kode → id (dengan value_maps dari pengguna)."""

    def __init__(self, kind: str, docs: list[dict], name_key: str = "name", vm: Optional[dict] = None):
        from services.ai_steward.duplicates import compact, norm_name, similarity
        self.kind, self.docs, self.vm = kind, docs, vm or {}
        self._sim, self._norm, self._compact = similarity, norm_name, compact
        self.by_code = {_key(d.get("code")): d for d in docs if d.get("code")}
        self.by_name = {_key(d.get(name_key)): d for d in docs if d.get(name_key)}
        self.name_key = name_key
        ent = "vendors" if kind in ("vendor", "customer") else "items"     # buang PT/CV/UD untuk nama badan usaha
        self.normed = [(self._norm(d.get(name_key), ent), self._compact(d.get(name_key), ent), d) for d in docs if d.get(name_key)]
        self.ent = ent

    def match(self, name: Any = None, code: Any = None, threshold: float = 0.86) -> tuple[Optional[dict], float, str]:
        raw = clean_text(name or code)
        if raw in self.vm:
            v = self.vm[raw]
            d = next((x for x in self.docs if x["id"] == v), None)
            return (d, 1.0, "dipilih") if d else (None, 0.0, "baru" if v == "__new__" else "lewati" if v == "__skip__" else "")
        if code and _key(code) in self.by_code:
            return self.by_code[_key(code)], 1.0, "kode"
        if name and _key(name) in self.by_name:
            return self.by_name[_key(name)], 1.0, "nama"
        if not name:
            return None, 0.0, ""
        n, c = self._norm(name, self.ent), self._compact(name, self.ent)
        best, sc = None, 0.0
        toks = set(n.split())
        for nn, cc, d in self.normed:
            s = max(self._sim(n, nn), self._sim(c, cc))
            other = set(nn.split())
            if self.ent == "vendors" and len(toks) >= 2 and len(other) >= 2 and (toks <= other or other <= toks):
                s = max(s, 0.9)               # badan usaha: "Mitra Boga" ⊂ "Mitra Boga Nusantara" → kemungkinan sama
                                              # (item tidak: "Bawang Putih Kupas" ≠ "Bawang Putih")
            if s > sc:
                best, sc = d, s
        if best and sc >= 0.999:
            return best, sc, "nama"          # sama setelah dinormalisasi (mis. "CV Sumber Segar" = "Sumber Segar")
        return (best, sc, "mirip") if best and sc >= threshold else (None, sc, "")

    def candidates(self, name: Any, k: int = 5) -> list[dict]:
        n, c = self._norm(name, self.ent), self._compact(name, self.ent)
        sc = sorted(((max(self._sim(n, nn), self._sim(c, cc)), d) for nn, cc, d in self.normed), key=lambda x: -x[0])
        return [{"value": d["id"], "label": d.get(self.name_key) + (f" ({d['code']})" if d.get("code") else "")} for s, d in sc[:k] if s >= 0.5]


async def _refs(target: str, vm: dict) -> dict[str, Refs]:
    db = get_db()
    out = {}
    need = {"purchases": ("vendor", "item", "outlet"), "opname": ("item", "outlet"), "opening_ap": ("vendor", "outlet"),
            "opening_ar": ("customer", "outlet"), "opening_stock": ("item", "outlet"), "budget": ("account", "outlet"),
            "opening_gl": ("account",), "items": ("item", "category"), "vendors": ("vendor",), "customers": ("customer",)}[target]
    if "vendor" in need:
        out["vendor"] = Refs("vendor", await db.vendors.find({"deleted_at": None}, {"_id": 0}).to_list(20000), vm=vm.get("vendor"))
    if "item" in need:
        out["item"] = Refs("item", await db.items.find({"deleted_at": None}, {"_id": 0}).to_list(50000), vm=vm.get("item"))
    if "customer" in need:
        out["customer"] = Refs("customer", await db.ar_customers.find({"deleted_at": None}, {"_id": 0}).to_list(20000), vm=vm.get("customer"))
    if "outlet" in need:
        out["outlet"] = Refs("outlet", await db.outlets.find({"deleted_at": None}, {"_id": 0}).to_list(500), vm=vm.get("outlet"))
    if "category" in need:
        out["category"] = Refs("category", await db.categories.find({"deleted_at": None}, {"_id": 0}).to_list(2000), vm=vm.get("category"))
    if "account" in need:
        accts = await db.chart_of_accounts.find({"deleted_at": None}, {"_id": 0}).to_list(5000)
        out["account"] = Refs("account", accts, vm=vm.get("account"))
    return out


def _acct(refs: dict, r: dict) -> tuple[Optional[dict], str]:
    a, sc, how = refs["account"].match(r.get("account_name"), r.get("account_code"), threshold=0.9)
    if a and a.get("is_postable") is False:
        return None, f"akun {a.get('code')} adalah akun induk (tidak bisa diposting)"
    return a, "" if a else f"akun '{r.get('account_code') or ''} {r.get('account_name') or ''}' tidak dikenal"


# ───────────────────────────── pratinjau ─────────────────────────────

async def preview(b: dict, ex: dict, user: dict) -> dict:
    target = b["target"]
    opts = b.get("options") or {}
    refs = await _refs(target, b.get("value_maps") or {})
    rows = ex["records"]
    out, unresolved = [], defaultdict(dict)
    db = get_db()
    default_outlet = opts.get("outlet_id")

    def unres(kind, raw):
        if raw and kind in refs and raw not in unresolved[kind]:
            unresolved[kind][raw] = refs[kind].candidates(raw)

    if target in ("items", "vendors", "customers"):
        kind = {"items": "item", "vendors": "vendor", "customers": "customer"}[target]
        seen = set()
        for r in rows:
            name = r.get("name")
            st, msg, match = "baru", "", None
            if not name:
                st, msg = "galat", "nama kosong"
            else:
                d, sc, how = refs[kind].match(name, r.get("code"), threshold=0.9)
                if d and how in ("kode", "nama", "dipilih"):
                    st, match, msg = "ubah", d, f"sudah ada ({how}) — field yang diisi akan diperbarui"
                elif d and how == "mirip":
                    st, match, msg = "mirip", d, f"mirip '{d.get('name')}' ({sc:.0%}) — {'dilewati' if opts.get('similar_action', 'lewati') == 'lewati' else 'dibuat baru'}"
                    unres(kind, name)
                if _key(name) in seen:
                    st, msg = "duplikat", "nama sama dengan baris lain di file"
                seen.add(_key(name))
            if target == "vendors" and r.get("npwp") and st in ("baru", "mirip"):
                dupn = next((v for v in refs["vendor"].docs if re.sub(r"\D", "", str(v.get("npwp") or "")) == re.sub(r"\D", "", r["npwp"])), None)
                if dupn:
                    st, match, msg = "ubah", dupn, f"NPWP sama dengan {dupn.get('name')}"
            out.append({**r, "status": st, "keterangan": msg, "match_id": (match or {}).get("id"), "match_name": (match or {}).get("name")})
    elif target in ("purchases", "opname", "opening_stock"):
        for r in rows:
            issues = []
            it, sc, how = refs["item"].match(r.get("item"), r.get("code"))
            if not it:
                issues.append(f"item '{r.get('item') or r.get('code')}' belum ada di master")
                unres("item", r.get("item") or r.get("code"))
            oid = None
            if r.get("outlet"):
                o, _, _ = refs["outlet"].match(r["outlet"], threshold=0.7)
                oid = (o or {}).get("id")
                if not o:
                    issues.append(f"toko '{r['outlet']}' tidak dikenal")
                    unres("outlet", r["outlet"])
            oid = oid or default_outlet
            if not oid:
                issues.append("toko belum ditentukan (kolom toko / opsi outlet_id)")
            vid = None
            if target == "purchases":
                v, _, _ = refs["vendor"].match(r.get("vendor"))
                vid = (v or {}).get("id")
                if not v:
                    issues.append(f"supplier '{r.get('vendor')}' tidak dikenal")
                    unres("vendor", r.get("vendor"))
                if r.get("unit_cost") is None and r.get("total") is not None and r.get("qty"):
                    r["unit_cost"] = round(r["total"] / r["qty"], 2)  # money-ok: harga per satuan (ADR-0004)
                if not r.get("qty") or r["qty"] <= 0:
                    issues.append("qty kosong/≤ 0")
            if target == "opname" and r.get("counted_qty") is None:
                issues.append("qty fisik kosong")
            if target == "opening_stock":
                if r.get("unit_cost") is None and r.get("total") is not None and r.get("qty"):
                    r["unit_cost"] = round(r["total"] / r["qty"], 2)  # money-ok: harga per satuan (ADR-0004)
                try:
                    _stock_batch(r)
                except ValidationError as e:
                    issues.append(e.message)
                if r.get("unit_cost") is None:
                    issues.append("harga pokok kosong (isi kolom harga atau nilai)")
            if it and r.get("unit") and it.get("unit_default") and _unit(r["unit"]) != _unit(it["unit_default"]):
                from services.ai_purchasing.units import dim_of
                if dim_of(_unit(r["unit"]))[0] != dim_of(it["unit_default"])[0]:
                    issues.append(f"satuan file '{r['unit']}' ≠ satuan item '{it['unit_default']}'")
            out.append({**r, "status": "galat" if issues else "siap", "keterangan": "; ".join(issues),
                        "item_id": (it or {}).get("id"), "item_name": (it or {}).get("name"), "outlet_id": oid, "vendor_id": vid,
                        "cocok_item": how})
        if target == "purchases":
            keys = {(r.get("vendor_id"), _key(r.get("invoice_no")), r.get("item_id")) for r in out if r.get("invoice_no")}
            if keys:
                async for h in db.purchase_history.find({"deleted_at": None, "invoice_key": {"$in": [k[1] for k in keys]}},
                                                        {"_id": 0, "vendor_id": 1, "invoice_key": 1, "item_id": 1}):
                    for r in out:
                        if (r.get("vendor_id"), _key(r.get("invoice_no")), r.get("item_id")) == (h["vendor_id"], h["invoice_key"], h["item_id"]):
                            r["status"], r["keterangan"] = "duplikat", "sudah pernah diimpor"
        if target == "opening_stock":  # L-10: saldo awal item yang sama (toko + item + tanggal) tidak diimpor dua kali
            d0 = _opening_date(opts)
            seen_s: set = set()
            for r in out:
                if r["status"] != "siap":
                    continue
                bno, exp = _stock_batch(r)
                k = stock_import_key(r.get("outlet_id"), r.get("item_id"), d0, bno, exp)
                q = {"movement_type": "opening", "outlet_id": r.get("outlet_id"), "item_id": r.get("item_id"),
                     "movement_date": d0, "deleted_at": None}
                if k != stock_import_key(r.get("outlet_id"), r.get("item_id"), d0):
                    # baris per batch: ganda bila batch yang sama, atau saldo awal item tanpa batch, sudah diimpor
                    q["$or"] = [{"import_key": {"$in": [k, stock_import_key(r.get("outlet_id"), r.get("item_id"), d0)]}},
                                {"import_key": {"$exists": False}}]
                if k in seen_s:
                    r["status"], r["keterangan"] = "duplikat", "item, toko & batch sama dengan baris lain di file"
                elif await db.inventory_movements.find_one(q, {"_id": 1}):
                    r["status"], r["keterangan"] = "duplikat", f"saldo awal item ini per {d0} sudah diimpor"
                seen_s.add(k)
    elif target in ("opening_ap", "opening_ar"):
        kind = "vendor" if target == "opening_ap" else "customer"
        seen_p: set = set()
        coll = db.ap_ledgers if target == "opening_ap" else db.ar_invoices
        for r in rows:
            issues = []
            p, _, _ = refs[kind].match(r.get(kind))
            if not p:
                issues.append(f"{'supplier' if kind == 'vendor' else 'pelanggan'} '{r.get(kind)}' tidak dikenal")
                unres(kind, r.get(kind))
            if not r.get("amount") or r["amount"] <= 0:
                issues.append("sisa ≤ 0")
            oid = None
            if r.get("outlet"):
                o, _, _ = refs["outlet"].match(r["outlet"], threshold=0.7)
                oid = (o or {}).get("id")
            st = "galat" if issues else "siap"
            if p and normalize_invoice_no(r.get("invoice_no")) and not issues:
                q = {"invoice_no": r["invoice_no"], "deleted_at": None, ("vendor_id" if kind == "vendor" else "customer_id"): p["id"]}
                if kind == "vendor":  # L-12: bandingkan nomor ternormalisasi (varian huruf/spasi/tanda baca)
                    q = {"invoice_no_norm": normalize_invoice_no(r["invoice_no"]), "vendor_id": p["id"],
                         "status": {"$in": AP_ACTIVE_STATUSES}, "deleted_at": None}
                else:  # L-36: nomor invoice AR unik lintas pelanggan (index ar_invoice_no_norm_unique)
                    q = {"invoice_no_norm": normalize_invoice_no(r["invoice_no"]), "deleted_at": None}
                if await coll.find_one(q, {"_id": 1}):
                    st, issues = "duplikat", ["invoice sudah ada"]
            if p and not issues and st == "siap":
                # L-10 / R4-37: kunci alami (juga untuk baris tanpa no. invoice) — di file ini & yang sudah diimpor
                ik = party_import_key(p["id"], r.get("invoice_no"), r.get("date") or _opening_date(opts), r.get("amount"))
                if ik in seen_p:
                    st, issues = "duplikat", ["baris sama dengan baris lain di file"]
                elif await coll.find_one({"import_key": ik, "deleted_at": None}, {"_id": 1}):
                    st, issues = "duplikat", ["saldo awal ini sudah pernah diimpor"]
                seen_p.add(ik)
            out.append({**r, "status": st, "keterangan": "; ".join(issues), "party_id": (p or {}).get("id"),
                        "party_name": (p or {}).get("name"), "outlet_id": oid or default_outlet})
    elif target in ("opening_gl", "budget"):
        for r in rows:
            a, err = _acct(refs, r)
            if not a:
                unres("account", r.get("account_code") or r.get("account_name"))
            amt_ok = (r.get("amount") if target == "budget" else (r.get("debit") or r.get("credit") or r.get("balance"))) not in (None, 0)
            issues = [e for e in [err, "" if amt_ok else "nominal kosong"] if e]
            oid = None
            if target == "budget" and r.get("outlet"):
                o, _, _ = refs["outlet"].match(r["outlet"], threshold=0.7)
                oid = (o or {}).get("id")
            if target == "budget" and not r.get("period") and not opts.get("period"):
                issues.append("periode kosong (kolom periode / opsi period)")
            out.append({**r, "status": "galat" if issues else "siap", "keterangan": "; ".join(issues), "coa_id": (a or {}).get("id"),
                        "coa_label": f"{a.get('code')} {a.get('name')}" if a else None, "coa_type": (a or {}).get("type"),
                        "outlet_id": oid or (default_outlet if target == "budget" else None)})
    counts = defaultdict(int)
    for r in out:
        counts[r["status"]] += 1
    summary = {"baris": len(out), **counts}
    if target == "opening_gl":
        ready = [r for r in out if r["status"] == "siap"]   # ADR-0012: Σ dalam integer sen
        dr = sum_cents(_s(r.get("debit")) + max(_s(r.get("balance")), 0) for r in ready)
        cr = sum_cents(_s(r.get("credit")) + max(-_s(r.get("balance")), 0) for r in ready)
        summary.update({"total_debit": cents_to_float(dr), "total_kredit": cents_to_float(cr), "selisih": cents_to_float(dr - cr)})
    elif target in ("opening_ap", "opening_ar", "purchases", "opening_stock", "budget"):
        k = {"purchases": "total", "opening_stock": "total"}.get(target, "amount")
        summary["total"] = cents_to_float(sum_cents(_line_sen(r, k) for r in out if r["status"] == "siap"))
    issues = list(ex.get("issues") or [])
    if target == "opening_gl" and abs(summary.get("selisih") or 0) > 1:
        issues.append({"level": "warning", "pesan": f"Neraca saldo tidak seimbang (selisih {_rp(summary['selisih'])}) — "
                                                      "selisih dibukukan ke Laba Ditahan bila diteruskan"})
    choices = {k: [{"value": d["id"], "label": (d.get("name") or d.get("full_name") or "") + (f" ({d['code']})" if d.get("code") else "")}
                   for d in refs[k].docs[:2000]] for k in unresolved if k in refs}
    return {"records_preview": out[:PREVIEW], "summary": summary, "issues": issues,
            "unresolved": {k: [{"raw": raw, "kandidat": c} for raw, c in v.items()] for k, v in unresolved.items()},
            "choices": choices, "target_label": mp.TARGET_LABELS.get(target, target)}


# ───────────────────────────── commit ─────────────────────────────

async def _code(coll, prefix: str) -> str:
    n = await get_db()[coll].count_documents({})
    while True:
        n += 1
        c = f"{prefix}-{n:04d}"
        if not await get_db()[coll].find_one({"code": c}, {"_id": 1}):
            return c


def _opening_date(opts: dict) -> str:
    if opts.get("opening_date"):
        return str(opts["opening_date"])[:10]
    return (today_local().replace(day=1) - timedelta(days=1)).isoformat()  # L-37: hari bisnis WIB (date.today() = jam server/UTC)


async def commit(b: dict, ex: dict, user: dict) -> dict:
    target = b["target"]
    _need(user, target)
    rows = await _all_rows(b, ex, user)
    if not any(r["status"] in ("baru", "ubah", "siap") or (r["status"] == "mirip" and (b.get("options") or {}).get("similar_action") == "baru")
               for r in rows):
        raise ValidationError("Tidak ada baris yang siap diimpor — perbaiki pemetaan/nilai yang belum dikenali")
    fn = {"items": _commit_master, "vendors": _commit_master, "customers": _commit_master, "purchases": _commit_purchases,
          "opname": _commit_opname, "opening_gl": _commit_opening_gl, "opening_ap": _commit_opening_party,
          "opening_ar": _commit_opening_party, "opening_stock": _commit_opening_stock, "budget": _commit_budget}[target]
    res = await fn(b, rows, user)
    res["dilewati"] = sum(1 for r in rows if r["status"] in ("galat", "duplikat") or (r["status"] == "mirip" and (b.get("options") or {}).get("similar_action", "lewati") == "lewati"))
    return res


async def _all_rows(b: dict, ex: dict, user: dict) -> list[dict]:
    """Pratinjau dibatasi PREVIEW baris; untuk commit hitung semua baris (dipotong per PREVIEW)."""
    out = []
    recs = ex["records"]
    for i in range(0, len(recs), PREVIEW):
        out += (await preview(b, {**ex, "records": recs[i:i + PREVIEW]}, user))["records_preview"]
    return out


async def _commit_master(b: dict, rows: list[dict], user: dict) -> dict:
    db = get_db()
    target = b["target"]
    sim_new = (b.get("options") or {}).get("similar_action") == "baru"
    coll = {"items": "items", "vendors": "vendors", "customers": "ar_customers"}[target]
    prefix = {"items": "IT", "vendors": "V", "customers": "C"}[target]
    cats = {_key(c["name"]): c async for c in db.categories.find({"deleted_at": None}, {"_id": 0})} if target == "items" else {}
    # Kode kategori unik (index categories.code). Nama yang sama setelah dinormalisasi sudah cocok lewat `cats`; nama
    # berbeda yang kodenya bentrok (mis. terpotong 20 karakter) diberi akhiran -2, -3, … — kategori lain, bukan duplikat.
    cat_codes = {c["code"] async for c in db.categories.find({"code": {"$type": "string"}, "deleted_at": None},
                                                           {"_id": 0, "code": 1})} if target == "items" else set()
    created, updated, cat_new = [], [], []
    for r in rows:
        if r["status"] in ("galat", "duplikat") or (r["status"] == "mirip" and not sim_new):
            continue
        doc: dict[str, Any] = {}
        if target == "items":
            if r.get("category"):
                c = cats.get(_key(r["category"]))
                if not c:
                    base = re.sub(r"[^A-Z0-9]+", "-", r["category"].upper())[:20]
                    code, n = base, 1
                    while code in cat_codes:
                        n += 1
                        code = f"{base[:20 - len(str(n)) - 1]}-{n}"
                    c = {"id": str(uuid.uuid4()), "code": code, "name": r["category"],
                         "type": "item", "active": True, "created_at": _now(), "updated_at": _now(), "deleted_at": None}
                    await db.categories.insert_one(c)
                    cat_codes.add(code)
                    cats[_key(r["category"])] = c
                    cat_new.append(c["id"])
                doc["category_id"] = c["id"]
            for f, k in (("unit", "unit_default"), ("cost", "std_cost"), ("min_stock", "min_stock")):
                if r.get(f) not in (None, ""):
                    doc[k] = _unit(r[f]) if f == "unit" else float(r[f])
        else:
            for f in ("contact_person", "phone", "email", "address", "city", "npwp", "bank_name", "bank_account_number"):
                if r.get(f):
                    doc[f] = str(r[f])
            if doc.get("bank_account_number"):
                doc["bank_account_no"] = doc["bank_account_number"]   # M-389: nama baku yang dibaca Master Data & Payment
            if r.get("payment_terms_days") is not None:
                doc["credit_terms_days" if target == "customers" else "payment_terms_days"] = int(r["payment_terms_days"])
            if r.get("credit_limit") is not None:
                doc["credit_limit"] = cents_to_float(_s(r["credit_limit"]))   # master non-sen: rupiah 2 desimal
        if r["status"] == "ubah" and r.get("match_id"):
            doc["updated_at"] = _now()
            await db[coll].update_one({"id": r["match_id"]}, {"$set": doc})
            updated.append(r["match_id"])
            continue
        doc.update({"id": str(uuid.uuid4()), "code": r.get("code") or await _code(coll, prefix), "name": r["name"], "active": True,
                    "is_active": True, "created_at": _now(), "updated_at": _now(), "deleted_at": None, "created_by": user["id"],
                    "source": "smart_import", "import_batch_id": b["id"]})
        if target == "customers":
            doc.setdefault("channel", "b2b")
            doc["total_outstanding"] = 0.0
        await db[coll].insert_one(doc)
        created.append(doc["id"])
    return {"dibuat": len(created), "diperbarui": len(updated), "created": {coll: created, "categories": cat_new}}


async def _commit_purchases(b: dict, rows: list[dict], user: dict) -> dict:
    db = get_db()
    mode = (b.get("options") or {}).get("purchase_mode") or "riwayat"
    ok = [r for r in rows if r["status"] == "siap"]
    if mode == "posting":
        perms = set(user.get("permissions") or [])
        if "*" not in perms and "procurement.gr.create" not in perms:
            from core.exceptions import ForbiddenError
            raise ForbiddenError("Mode posting butuh izin procurement.gr.create")
        from services import procurement_service
        groups: dict[tuple, list] = defaultdict(list)
        for r in ok:
            groups[(r["vendor_id"], r.get("invoice_no") or "", r.get("date"), r["outlet_id"])].append(r)
        grs, failed = [], []
        for (vid, inv, d, oid), ls in groups.items():
            payload = {"vendor_id": vid, "outlet_id": oid, "receive_date": d, "invoice_no": inv or None, "invoice_date": d,
                       "notes": f"Impor pembelian historis ({b.get('filename')})",
                       "lines": [{"item_id": r["item_id"], "item_name": r["item_name"], "qty_ordered": r["qty"], "qty_received": r["qty"],
                                  "unit": r.get("unit") or None, "unit_cost": r["unit_cost"]} for r in ls]}
            try:
                gr = await procurement_service.post_gr(payload, user=user)
                grs.append(gr["id"])
            except Exception as e:  # noqa: BLE001
                failed.append({"invoice": inv, "tanggal": d, "error": str(e)[:200]})
        return {"mode": mode, "gr_dibuat": len(grs), "gagal": failed, "created": {"goods_receipts": grs}}
    docs = [{"id": str(uuid.uuid4()), "batch_id": b["id"], "date": r["date"], "vendor_id": r["vendor_id"], "vendor_name": r.get("vendor"),
             "invoice_no": r.get("invoice_no"), "invoice_key": _key(r.get("invoice_no")), "outlet_id": r["outlet_id"], "item_id": r["item_id"],
             "item_name": r["item_name"], "qty": r["qty"], "unit": _unit(r.get("unit")), "unit_cost": r["unit_cost"],
             "total": cents_to_float(_line_sen(r, "total")), "created_at": _now(), "created_by": user["id"], "deleted_at": None}
            for r in ok]
    if docs:
        await db.purchase_history.insert_many(docs)
    return {"mode": mode, "baris_riwayat": len(docs), "nilai": cents_to_float(sum_cents(to_cents(d["total"]) for d in docs)),
            "created": {"purchase_history": [d["id"] for d in docs]}}


async def _commit_opname(b: dict, rows: list[dict], user: dict) -> dict:
    from services import inventory_service
    ok = [r for r in rows if r["status"] == "siap"]
    by_o: dict[str, list] = defaultdict(list)
    for r in ok:
        by_o[r["outlet_id"]].append(r)
    sessions = []
    for oid, ls in by_o.items():
        sess = await inventory_service.start_opname({"outlet_id": oid, "notes": f"Impor hasil hitung ({b.get('filename')})"}, user=user)
        await inventory_service.update_opname_lines(sess["id"], [{"item_id": r["item_id"], "counted_qty": r["counted_qty"]} for r in ls], user=user)
        sessions.append({"id": sess["id"], "doc_no": sess.get("doc_no"), "outlet_id": oid, "item": len(ls)})
    return {"sesi_opname": sessions, "catatan": "Sesi opname berstatus berjalan untuk bulan ini. Periksa periode dan hitungannya, lalu ajukan di Stock Opname.",
            "created": {"opname_sessions": [s["id"] for s in sessions]}}


async def _post(entry_date: str, desc: str, lines: list[dict], user: dict, outlet_id: Optional[str] = None,
                *, with_subledger: bool = False) -> dict:
    """L-42: saldo awal hutang/piutang/stok menulis dokumen pembantunya dalam transaksi yang sama → boleh ke akun kontrol
    (`with_subledger`); akunnya tetap (akun kontrol ↔ laba ditahan) dan nilainya = dokumen pembantu, jadi tidak lewat
    pengajuan. Saldo awal GL saja = jurnal bebas akun → tunduk pada aturan JE manual: akun kontrol butuh izin khusus, dan
    tanpa izin melewati dua orang jurnalnya DIAJUKAN (`_commit_opening_gl`, SEC-3)."""
    from services import finance_service
    return await finance_service.post_manual_journal(
        _opening_payload(entry_date, desc, lines, outlet_id), user=user, allow_control_accounts=with_subledger,
        sod_exempt="saldo awal bersama buku pembantunya (hutang/piutang/stok), akun tetap" if with_subledger else None)


def _opening_payload(entry_date: str, desc: str, lines: list[dict], outlet_id: Optional[str] = None) -> dict:
    return {"entry_date": entry_date, "description": desc[:200], "outlet_id": outlet_id, "lines": lines,
            "reference": {"source": "opening_import"}}


async def _commit_opening_gl(b: dict, rows: list[dict], user: dict) -> dict:
    from services import gl_mapping
    d = _opening_date(b.get("options") or {})
    ok = [r for r in rows if r["status"] == "siap"]
    by: dict[str, int] = defaultdict(int)   # ADR-0012: saldo per akun dalam integer sen
    for r in ok:
        by[r["coa_id"]] += _s(r.get("debit")) - _s(r.get("credit")) + _s(r.get("balance"))
    lines = [{"coa_id": c, "dr": cents_to_float(v) if v > 0 else 0, "cr": cents_to_float(-v) if v < 0 else 0,
              "memo": "Saldo awal migrasi"} for c, v in by.items() if v]
    diff_sen = sum_cents(v for v in by.values() if v)
    diff = cents_to_float(diff_sen)
    if diff_sen:
        re_coa = await gl_mapping.resolve("retained_earnings")
        lines.append({"coa_id": re_coa, "dr": -diff if diff < 0 else 0, "cr": diff if diff > 0 else 0, "memo": "Selisih saldo awal → Laba Ditahan"})
    if not lines:
        raise ValidationError("Tidak ada saldo untuk dibukukan")
    desc = f"Saldo awal migrasi per {d}"
    out = {"akun": len(by), "selisih_ke_laba_ditahan": diff}
    from services._approval.permissions import has_sod_override
    if not await has_sod_override(user):   # SEC-3: pengimpor tidak memposting jurnalnya sendiri
        from services._finance.journal_requests import submit_request
        req = await submit_request(_opening_payload(d, desc, lines), user=user)
        return {**out, "jurnal": "diajukan — belum masuk buku besar sampai orang lain mempostingnya di Finance › Jurnal",
                "created": {"manual_journal_requests": [req["id"]]}}
    je = await _post(d, desc, lines, user)
    return {**out, "jurnal": je.get("doc_no"), "created": {"journal_entries": [je["id"]]}}


async def _commit_opening_party(b: dict, rows: list[dict], user: dict) -> dict:
    from services import gl_mapping
    db = get_db()
    ap = b["target"] == "opening_ap"
    opts = b.get("options") or {}
    d = _opening_date(opts)
    docs: list[dict] = []
    seen: set = set()
    for r in rows:
        if r["status"] != "siap":
            continue
        inv_date = r.get("date") or d
        due = r.get("due_date") or inv_date
        amt_sen = to_cents(r["amount"], rounding=HALF_UP)   # P3/F2 (ADR-0012): saldo awal ditulis ganda (sen + cermin)
        amt = cents_to_float(amt_sen)
        ik = party_import_key(r["party_id"], r.get("invoice_no"), inv_date, amt)
        if ik in seen:  # baris kembar lintas potongan pratinjau — tidak disisipkan dua kali (L-10)
            continue
        seen.add(ik)
        if ap:
            doc = {"id": str(uuid.uuid4()), "vendor_id": r["party_id"], "gr_id": None, "outlet_id": r.get("outlet_id"),
                   "invoice_no": r.get("invoice_no"), **({"invoice_no_norm": normalize_invoice_no(r.get("invoice_no"))}
                                                          if normalize_invoice_no(r.get("invoice_no")) else {}),
                   "invoice_date": inv_date, "period": inv_date[:7], "due_date": due, **dual("amount", amt_sen),
                   **dual("balance", amt_sen), **{f"{f}_sen": 0 for f in _AP_ZERO}, **mark("ap_ledgers"), "currency": "IDR", "status": "open", "payments": [], "description": "Saldo awal (impor)",
                   "opening": True, "import_batch_id": b["id"], "import_key": ik, "posted_at": _now(), "created_at": _now(),
                   "updated_at": _now(), "deleted_at": None, "created_by": user["id"]}
        else:
            inv_no = r.get("invoice_no") or f"OB-{uuid.uuid4().hex[:6].upper()}"
            doc = {"id": str(uuid.uuid4()), "invoice_no": inv_no, "invoice_no_norm": normalize_invoice_no(inv_no),  # L-36
                   "customer_id": r["party_id"],
                   "customer_name": r.get("party_name"), "channel": "b2b", "invoice_date": inv_date, "due_date": due, "period": inv_date[:7],
                   "lines": [{"description": "Saldo awal piutang", "qty": 1, "unit_price": amt, **dual("discount", 0),
                              **dual("dpp", amt_sen), "ppn_rate": 0, **dual("ppn", 0)}],
                   **dual("subtotal", amt_sen), **dual("tax_amount", 0), **dual("total_amount", amt_sen),
                   **dual("paid_amount", 0), **dual("outstanding", amt_sen), **AR_ZERO_SEN, **mark("ar_invoices"),
                   "status": "sent",
                   "outlet_id": r.get("outlet_id"), "opening": True, "import_batch_id": b["id"], "import_key": ik, "receipts": [],
                   "created_at": _now(), "updated_at": _now(), "deleted_at": None, "created_by": user["id"]}
        docs.append(doc)
    total = cents_to_float(sum_cents(doc["amount_sen"] if ap else doc["total_amount_sen"] for doc in docs))
    lines = None
    if docs and opts.get("post_gl", True):
        re_coa = await gl_mapping.resolve("retained_earnings")
        ctl = await gl_mapping.resolve("accounts_payable") if ap else await gl_mapping.resolve_or("ar_receivable", "cards_receivable")
        lines = ([{"coa_id": re_coa, "dr": total, "cr": 0, "memo": "Saldo awal hutang"}, {"coa_id": ctl, "dr": 0, "cr": total, "memo": "Saldo awal hutang"}]
                 if ap else [{"coa_id": ctl, "dr": total, "cr": 0, "memo": "Saldo awal piutang"}, {"coa_id": re_coa, "dr": 0, "cr": total, "memo": "Saldo awal piutang"}])
    coll = db.ap_ledgers if ap else db.ar_invoices
    jes: list[str] = []

    # R4-35 (audit 2026-12-12): dokumen + jurnal saldo awal SATU transaksi — dulu disisipkan per baris lalu satu jurnal,
    # galat di tengah meninggalkan hutang/piutang tanpa jurnal. Invoice kembar (balapan, index unik L-12) membatalkan
    # seluruh batch (bukan dilewati diam-diam) → pratinjau ulang menandainya duplikat.
    async def _write() -> None:
        jes.clear()
        for doc in docs:
            doc.pop("_id", None)
        try:
            if docs:
                await coll.insert_many(docs, ordered=True)
            if lines:
                je = await _post(d, f"Saldo awal {'hutang' if ap else 'piutang'} per {d} ({len(docs)} invoice)", lines, user,
                                 with_subledger=True)
                jes.append(je["id"])
        except Exception:
            if not tx_active():  # fallback standalone: hapus dokumen yang sempat tersisip
                await coll.delete_many({"import_batch_id": b["id"], "id": {"$in": [x["id"] for x in docs]}})
            raise

    try:
        await run_in_transaction(_write)
    except (DuplicateKeyError, BulkWriteError) as e:  # invoice sama baru dicatat proses lain (index unik L-12) — tak ada yang tersimpan
        if isinstance(e, BulkWriteError) and any(w.get("code") != 11000 for w in (e.details or {}).get("writeErrors") or []):
            raise
        raise ConflictError("Sebagian invoice baru saja tercatat oleh proses lain — pratinjau ulang batch ini "
                            "(baris tersebut akan ditandai duplikat)", code="IMPORT_DUPLICATE_INVOICE")
    return {"dokumen": len(docs), "total": total,
            "created": {("ap_ledgers" if ap else "ar_invoices"): [x["id"] for x in docs], "journal_entries": jes}}


async def _commit_opening_stock(b: dict, rows: list[dict], user: dict) -> dict:
    from services import gl_mapping
    opts = b.get("options") or {}
    d = _opening_date(opts)
    from services._inventory import movement_types as MT
    from services._inventory.valuation import amount_sen, link_journal, record_movements, reverse_movements
    specs, seen = [], set()
    for r in rows:
        if r["status"] != "siap":
            continue
        bno, exp = _stock_batch(r)
        k = stock_import_key(r.get("outlet_id"), r.get("item_id"), d, bno, exp)
        if k in seen:  # L-10: kunci alami toko + item + tanggal (+ batch) — juga lintas potongan pratinjau
            continue
        seen.add(k)
        # ADR-0013: item terlacak → batch & kedaluwarsa dari file (kosong = batch tanpa nomor, seperti dulu)
        specs.append({"outlet_id": r["outlet_id"], "item_id": r["item_id"], "movement_type": MT.OPENING, "movement_date": d,
                      "qty": float(r["qty"]), "total_cost_sen": amount_sen(r["qty"], r["unit_cost"]),
                      **({"batch_no": bno} if bno else {}), **({"expiry_date": exp} if exp else {}),
                      "ref_type": "import_batch", "ref_id": b["id"],
                      "ref_doc": f"IMPOR {b.get('filename') or ''}"[:60], "notes": "Saldo awal stok (impor)",
                      "import_batch_id": b["id"], "import_key": k, "created_by": user["id"], "updated_by": user["id"]})
    re_coa = await gl_mapping.resolve("retained_earnings") if specs and opts.get("post_gl", True) else None
    movs: list[dict] = []
    jes: list[str] = []

    # R4-35: mutasi (lewat satu pintu valuasi L-15/L-40 — rata-rata tertimbang dimulai di sini) + jurnal saldo awal
    # dalam SATU transaksi
    async def _write() -> None:
        movs.clear()
        jes.clear()
        try:
            movs.extend(await record_movements(specs))
            if movs and re_coa:
                by_o: dict[str, int] = defaultdict(int)       # sen (ADR-0012): jurnal = Σ nilai mutasi persis
                for m in movs:
                    by_o[m["outlet_id"]] += m["total_cost_sen"]
                for oid, v in by_o.items():
                    inv = await gl_mapping.resolve("inventory", scope_outlet_id=oid)
                    je = await _post(d, f"Saldo awal persediaan per {d}", [
                        {"coa_id": inv, "dr": cents_to_float(v), "cr": 0, "memo": "Saldo awal persediaan", "dim_outlet": oid},
                        {"coa_id": re_coa, "dr": 0, "cr": cents_to_float(v), "memo": "Saldo awal persediaan", "dim_outlet": oid}],
                        user, outlet_id=oid, with_subledger=True)
                    jes.append(je["id"])
                    await link_journal([m["id"] for m in movs if m["outlet_id"] == oid], je["id"])
        except Exception:
            if not tx_active():  # fallback standalone: kompensasi (saldo biaya ikut dikembalikan)
                if movs:
                    await reverse_movements(ids=[m["id"] for m in movs], hard=True)
                for je_id in jes:
                    await _void_journal(je_id, user)
            raise

    await run_in_transaction(_write)
    return {"mutasi_saldo_awal": len(movs), "nilai": cents_to_float(sum(m["total_cost_sen"] for m in movs)),
            "created": {"inventory_movements": [m["id"] for m in movs], "journal_entries": jes}}


async def _void_journal(je_id: str, user: dict) -> None:
    from services._finance.journals import reverse_journal
    try:
        await reverse_journal(je_id, user=user, reason="Kompensasi impor saldo awal gagal",
                              allow_sources=("manual", None))
    except Exception:  # noqa: BLE001 — kompensasi best-effort (fallback tanpa transaksi)
        pass


async def _commit_budget(b: dict, rows: list[dict], user: dict) -> dict:
    from services._budget.crud import create_budget
    opts = b.get("options") or {}
    ok = [r for r in rows if r["status"] == "siap"]
    groups: dict[tuple, list] = defaultdict(list)
    for r in ok:
        groups[(r.get("period") or opts.get("period"), r.get("outlet_id"))].append(r)
    ids = []
    for (period, oid), ls in groups.items():
        bud = await create_budget({"name": f"Budget {period} (impor)", "period": period, "period_type": "monthly", "outlet_id": oid,
                                   "lines": [{"coa_id": r["coa_id"], "amount": cents_to_float(_s(r["amount"]))} for r in ls],
                                   "notes": f"Impor dari {b.get('filename')}"}, user_id=user["id"])
        ids.append(bud["id"])
    return {"budget_dibuat": len(ids), "created": {"budgets": ids}}


# ───────────────────────────── rollback ─────────────────────────────

async def _rollback_blockers(b: dict, created: dict) -> list[str]:
    """L-10 (audit 2026-12-12; R4-36): dokumen turunan yang membuat rollback tidak aman. Dulu jurnal saldo awal dibalik
    PENUH sementara hutang/piutang yang sudah dibayar tetap tersimpan (buku besar ≠ buku pembantu)."""
    from services import payment_service, credit_note_service
    from services.inventory_service import _on_hand_qty
    db = get_db()
    out: list[str] = []
    ap_ids = created.get("ap_ledgers") or []
    if ap_ids:
        n = await db.ap_ledgers.count_documents({"id": {"$in": ap_ids}, "deleted_at": None,
                                                 "$or": [{"payments.0": {"$exists": True}},
                                                         {"status": {"$nin": ["open"]}}]})
        if n:
            out.append(f"{n} hutang saldo awal sudah dibayar/dipotong")
        open_pay = 0
        for ap_id in ap_ids:
            open_pay += len(await payment_service.open_payments_for(ap_ledger_id=ap_id))
            if await credit_note_service.active_notes_for_ref(ap_id):
                out.append("ada nota debit/kredit untuk hutang saldo awal")
                break
        if open_pay:
            out.append(f"{open_pay} Payment Request terbuka untuk hutang saldo awal")
    ar_ids = created.get("ar_invoices") or []
    if ar_ids:
        n = await db.ar_invoices.count_documents({"id": {"$in": ar_ids}, "deleted_at": None,
                                                  "$or": [{"paid_amount_sen": {"$gt": 0}}, {"receipts.0": {"$exists": True}},
                                                          {"status": {"$in": [ArStatus.PAID, ArStatus.PARTIAL,
                                                                              ArStatus.WRITTEN_OFF, ArStatus.CANCELLED]}}]})
        if n:
            out.append(f"{n} piutang saldo awal sudah dibayar/dikoreksi")
        for ar_id in ar_ids:
            if await credit_note_service.active_notes_for_ref(ar_id):
                out.append("ada nota kredit untuk piutang saldo awal")
                break
    mov_ids = created.get("inventory_movements") or []
    if mov_ids:  # stok saldo awal yang sudah terpakai: membatalkannya membuat stok minus
        short = []
        async for m in db.inventory_movements.find({"id": {"$in": mov_ids}, "deleted_at": None},
                                                   {"_id": 0, "outlet_id": 1, "item_id": 1, "qty": 1}):
            if await _on_hand_qty(db, m["outlet_id"], m["item_id"]) - float(m.get("qty") or 0) < -1e-6:
                short.append(m["item_id"])
        if short:
            out.append(f"stok saldo awal {len(short)} item sudah terpakai (pembatalan membuat stok minus)")
    ops = created.get("opname_sessions") or []
    if ops and await db.opname_sessions.count_documents({"id": {"$in": ops}, "deleted_at": None,
                                                         "status": {"$ne": "in_progress"}}):
        out.append("sesi opname dari impor sudah diajukan/diposting")
    # master baru dari impor yang sudah dipakai dokumen lain (R2-04: hapus master tidak boleh meninggalkan yatim)
    from services import procurement_service
    used_v = 0
    for vid in created.get("vendors") or []:
        ob = await procurement_service.vendor_open_obligations(vid)
        used_v += 1 if (ob["open_ap"] or ob["open_po"]) else 0
    if used_v:
        out.append(f"{used_v} supplier dari impor sudah punya PO/hutang terbuka")
    items = created.get("items") or []
    if items and await db.inventory_movements.count_documents({"item_id": {"$in": items}, "deleted_at": None,
                                                                "import_batch_id": {"$ne": b["id"]}}):
        out.append("item dari impor sudah punya mutasi stok")
    custs = created.get("ar_customers") or []
    if custs and await db.ar_invoices.count_documents({"customer_id": {"$in": custs}, "deleted_at": None,
                                                       "import_batch_id": {"$ne": b["id"]}}):
        out.append("pelanggan dari impor sudah punya invoice")
    return out


async def rollback(b: dict, user: dict) -> dict:
    from services._finance.journals import reverse_journal
    db = get_db()
    created = ((b.get("result") or {}).get("created")) or {}
    blockers = await _rollback_blockers(b, created)
    if blockers:
        raise ValidationError("Impor tidak bisa dibatalkan: " + "; ".join(blockers) +
                              " — batalkan dokumen turunannya dulu atau koreksi lewat jurnal/nota")
    now = _now()
    out: dict[str, int] = {}
    from services._finance.journal_requests import withdraw_for_source
    je_ids = list(created.get("journal_entries") or [])
    for rid in created.get("manual_journal_requests") or []:   # SEC-3: saldo awal GL yang diajukan
        je_id = await withdraw_for_source(rid, user=user, reason=f"Impor dibatalkan ({b.get('filename') or b['id'][:8]})")
        if je_id:
            je_ids.append(je_id)
        else:
            out["pengajuan_jurnal_ditarik"] = out.get("pengajuan_jurnal_ditarik", 0) + 1
    for je_id in je_ids:
        try:
            await reverse_journal(je_id, user=user, reason=f"Batalkan impor {b['id'][:8]}")
            out["jurnal_dibalik"] = out.get("jurnal_dibalik", 0) + 1
        except Exception:  # noqa: BLE001
            out["jurnal_gagal_dibalik"] = out.get("jurnal_gagal_dibalik", 0) + 1
    for coll in ("items", "vendors", "ar_customers", "categories", "purchase_history", "budgets"):
        ids = created.get(coll) or []
        if ids:
            r = await db[coll].update_many({"id": {"$in": ids}, "deleted_at": None}, {"$set": {"deleted_at": now}})
            out[coll] = r.modified_count
    if created.get("ap_ledgers"):
        r = await db.ap_ledgers.update_many({"id": {"$in": created["ap_ledgers"]}, "payments": {"$size": 0}}, {"$set": {"deleted_at": now}})
        out["hutang"] = r.modified_count
    if created.get("ar_invoices"):
        # P4 / G19 (ADR-0015): "belum ada pelunasan" dibaca dari `paid_amount_sen` (zero_default — selalu ada sesudah backfill)
        r = await db.ar_invoices.update_many({"id": {"$in": created["ar_invoices"]}, "paid_amount_sen": 0},
                                             {"$set": {"deleted_at": now}})
        out["piutang"] = r.modified_count
    if created.get("inventory_movements"):
        from services._inventory.valuation import reverse_movements
        out["mutasi_stok"] = await reverse_movements(ids=created["inventory_movements"])  # saldo biaya ikut dikembalikan
    if created.get("opname_sessions"):
        r = await db.opname_sessions.update_many({"id": {"$in": created["opname_sessions"]}, "status": "in_progress"}, {"$set": {"deleted_at": now}})
        out["opname"] = r.modified_count
    if created.get("goods_receipts"):
        out["gr_tidak_dibatalkan"] = len(created["goods_receipts"])        # GR terposting dibatalkan lewat modul GR
    return out
