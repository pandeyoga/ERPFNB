"""Aturan rekonsiliasi bank (audit 30 Nov F3d).

Mutasi bank yang tidak punya pasangan transaksi di sistem (biaya administrasi, bunga, pajak bunga, biaya transfer,
potongan MDR) dulu harus dijurnal manual satu per satu. Aturan = "bila keterangan mutasi mengandung kata X (arah
masuk/keluar, rentang nominal opsional, rekening tertentu opsional) → bukukan ke akun Y". Menjalankan aturan pada sesi
rekonsiliasi: baris yang belum cocok & cocok dengan aturan dibuatkan jurnal (Dr akun / Cr bank untuk uang keluar,
Dr bank / Cr akun untuk uang masuk), lalu baris ditandai cocok dengan jurnal itu (match_type "rule"). Lepas
pasangan baris aturan = jurnalnya dibalik. Jurnal idempoten per BARIS FISIK mutasi (P2-5 / L-43: rekening + `row_key`,
bukan per sesi) — rekening koran tumpang tindih yang diunggah dua kali tidak membukukan biaya admin/bunga dua kali.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import legacy_to_cents, read_cents

DIRECTIONS = {"out": "Uang keluar (debit rekening)", "in": "Uang masuk (kredit rekening)", "any": "Keduanya"}
SOURCE = "bank_rule"

# Aturan bawaan (dibuat sekali lewat "Tambah aturan bawaan"); akun lewat kunci Pemetaan Akun.
DEFAULT_RULES = [
    {"name": "Biaya administrasi bank", "keywords": "biaya adm|by adm|adm bank|biaya admin|administrasi", "direction": "out",
     "gl_key": "bank_charges"},
    {"name": "Biaya transfer / kliring", "keywords": "biaya transfer|biaya trf|by trf|biaya kliring|bi-fast|rtgs fee",
     "direction": "out", "gl_key": "bank_charges"},
    {"name": "Bunga / jasa giro", "keywords": "bunga|jasa giro|interest", "direction": "in", "gl_key": "interest_income"},
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _keywords(raw) -> list[str]:
    items = raw if isinstance(raw, list) else str(raw or "").split("|")
    return [k.strip().lower() for k in items if k and k.strip()][:20]


def matches(rule: dict, row: dict, bank_account_id: Optional[str] = None) -> bool:
    if rule.get("active") is False:
        return False
    if rule.get("bank_account_id") and bank_account_id and rule["bank_account_id"] != bank_account_id:
        return False
    amt = read_cents(row, "amount")   # integer sen; batas aturan (rupiah) dibandingkan dalam sen
    if not amt or (rule.get("direction") == "out" and amt > 0) or (rule.get("direction") == "in" and amt < 0):
        return False
    a = abs(amt)
    if rule.get("min_amount") not in (None, "") and a < legacy_to_cents(rule["min_amount"]):
        return False
    if rule.get("max_amount") not in (None, "") and a > legacy_to_cents(rule["max_amount"]):
        return False
    desc = (row.get("description") or "").lower()
    return any(k in desc for k in rule.get("keywords") or [])


async def _coa(coa_id: str) -> dict:
    c = await get_db().chart_of_accounts.find_one({"id": coa_id, "deleted_at": None}) if coa_id else None
    if not c:
        raise ValidationError("Pilih akun lawan", field="coa_id")
    if c.get("is_postable") is False or c.get("active") is False:
        raise ValidationError(f"Akun {c.get('code')} adalah akun header/nonaktif", field="coa_id")
    return c


async def list_rules() -> list[dict]:
    rows = await get_db().bank_recon_rules.find({"deleted_at": None}, {"_id": 0}).sort(
        [("priority", 1), ("name", 1)]).to_list(500)
    coas = {c["id"]: c async for c in get_db().chart_of_accounts.find(
        {"id": {"$in": [r.get("coa_id") for r in rows]}}, {"_id": 0, "id": 1, "code": 1, "name": 1})}
    for r in rows:
        c = coas.get(r.get("coa_id")) or {}
        r["coa_code"], r["coa_name"] = c.get("code"), c.get("name")
        r["keywords_text"] = " | ".join(r.get("keywords") or [])
    return [serialize(r) for r in rows]


async def save_rule(payload: dict, *, user: dict, rule_id: Optional[str] = None) -> dict:
    db = get_db()
    existing = None
    if rule_id:
        existing = await db.bank_recon_rules.find_one({"id": rule_id, "deleted_at": None})
        if not existing:
            raise NotFoundError("Aturan")
    data = {**(existing or {}), **{k: v for k, v in payload.items() if k in (
        "name", "keywords", "direction", "coa_id", "bank_account_id", "min_amount", "max_amount", "memo",
        "priority", "active")}}
    if not str(data.get("name") or "").strip():
        raise ValidationError("Nama aturan wajib diisi", field="name")
    data["keywords"] = _keywords(data.get("keywords"))
    if not data["keywords"] or any(len(k) < 3 for k in data["keywords"]):
        raise ValidationError("Isi kata kunci (min. 3 huruf, pisahkan dengan |)", field="keywords")
    data["direction"] = data.get("direction") or "out"
    if data["direction"] not in DIRECTIONS:
        raise ValidationError("direction: out | in | any", field="direction")
    coa = await _coa(data.get("coa_id"))
    if data.get("bank_account_id") and not await db.bank_accounts.find_one({"id": data["bank_account_id"]}, {"_id": 1}):
        raise ValidationError("Rekening tidak dikenal", field="bank_account_id")
    for f in ("min_amount", "max_amount"):
        data[f] = float(data[f]) if data.get(f) not in (None, "") else None
    data.update({"priority": int(data.get("priority") or 100), "active": data.get("active", True) is not False,
                 "coa_code": coa.get("code"), "updated_at": _now(), "updated_by": user["id"]})
    if existing:
        data.pop("_id", None)
        await db.bank_recon_rules.update_one({"id": rule_id}, {"$set": data})
    else:
        data.update({"id": str(uuid.uuid4()), "hit_count": 0, "created_at": _now(), "created_by": user["id"],
                     "deleted_at": None})
        await db.bank_recon_rules.insert_one(data)
    await audit_log(user_id=user["id"], entity_type="bank_recon_rule", entity_id=data["id"],
                    action="update" if existing else "create")
    return serialize(await db.bank_recon_rules.find_one({"id": data["id"]}, {"_id": 0}))


async def delete_rule(rule_id: str, *, user: dict) -> dict:
    res = await get_db().bank_recon_rules.update_one({"id": rule_id, "deleted_at": None}, {"$set": {"deleted_at": _now()}})
    if not res.matched_count:
        raise NotFoundError("Aturan")
    await audit_log(user_id=user["id"], entity_type="bank_recon_rule", entity_id=rule_id, action="delete")
    return {"id": rule_id, "deleted": True}


async def add_defaults(*, user: dict) -> dict:
    """Tambah aturan bawaan yang belum ada (akun dari Pemetaan Akun)."""
    from services import gl_mapping
    db = get_db()
    added = []
    for d in DEFAULT_RULES:
        if await db.bank_recon_rules.find_one({"name": d["name"], "deleted_at": None}, {"_id": 1}):
            continue
        try:
            coa_id = await gl_mapping.resolve(d["gl_key"])
        except Exception:  # noqa: BLE001 — akun belum dipetakan → lewati
            continue
        added.append((await save_rule({**d, "coa_id": coa_id}, user=user))["name"])
    return {"added": added}


def _row_match(session: dict, rules: list[dict], skip_keys: frozenset = frozenset()) -> list[tuple[dict, dict]]:
    out = []
    for row in session.get("rows") or []:
        if row.get("matched") or row.get("exception") or row.get("row_key") in skip_keys:
            continue
        rule = next((r for r in rules if matches(r, row, session.get("bank_account_id"))), None)
        if rule:
            out.append((row, rule))
    return out


async def _rule_source_id(session: dict, row: dict) -> str:
    """Kunci idempotensi jurnal aturan per baris FISIK (rekening + `row_key`, P2-5 / L-43 — dulu `{sesi}:{baris}`: sesi
    tumpang tindih membukukan mutasi yang sama dua kali). Baris yang dilepas (jurnalnya dibalik) lalu diterapkan ulang
    butuh kunci BARU — dulu `_post_journal` mengembalikan jurnal lama yang sudah dibalik sehingga baris "cocok" ke jurnal
    yang efeknya nol (L-43 / A1-12)."""
    base = f"{session.get('bank_account_id')}:{row['row_key']}"
    keys = [base] + [f"{base}:{i}" for i in range(1, 50)]
    used = await get_db().journal_entries.count_documents(
        {"source_type": SOURCE, "source_id": {"$in": keys}, "reversed": True, "deleted_at": None})
    return keys[min(used, len(keys) - 1)]


async def apply_rules(session_id: str, *, user: dict, dry_run: bool = False) -> dict:
    from services._bank_recon.session import get_session, save_rows
    from services._journal._common import _post_journal
    db = get_db()
    session = await get_session(session_id)
    if session.get("status") == "committed":
        raise ConflictError("Sesi sudah di-commit")
    bank_gl = session.get("gl_account_id")
    if not bank_gl:
        raise ValidationError("Rekening sesi ini belum ditautkan ke akun GL — atur di Kas & Bank › Rekening",
                              code="ACCOUNT_GL_MISSING")
    rules = sorted([r for r in await db.bank_recon_rules.find({"deleted_at": None, "active": {"$ne": False}},
                                                               {"_id": 0}).to_list(500)],
                   key=lambda r: (int(r.get("priority") or 100), r.get("name") or ""))
    from services._bank_recon.row_keys import claims_elsewhere
    pairs = _row_match(session, rules, frozenset(await claims_elsewhere(session)))
    preview = [{"row_id": row["id"], "date": row.get("date"), "description": row.get("description"),
                "amount": row.get("amount"), "rule_id": rule["id"], "rule_name": rule["name"],
                "coa_code": rule.get("coa_code")} for row, rule in pairs]
    if dry_run or not pairs:
        return {"applied": 0, "proposals": preview}
    applied, hits = 0, {}
    for row, rule in pairs:
        signed = read_cents(row, "amount")   # integer sen; baris jurnal ber-sen (Dr = Cr eksak)
        amt = abs(signed)
        memo = (rule.get("memo") or row.get("description") or rule["name"])[:200]
        lines = ([{"coa_id": rule["coa_id"], "dr_sen": amt, "cr_sen": 0, "memo": memo},
                  {"coa_id": bank_gl, "dr_sen": 0, "cr_sen": amt, "memo": memo}]
                 if signed < 0 else
                 [{"coa_id": bank_gl, "dr_sen": amt, "cr_sen": 0, "memo": memo},
                  {"coa_id": rule["coa_id"], "dr_sen": 0, "cr_sen": amt, "memo": memo}])
        je = await _post_journal(entry_date=row["date"], description=f"Mutasi bank — {rule['name']}",
                                 source_type=SOURCE, source_id=await _rule_source_id(session, row),
                                 lines=lines, user_id=user["id"])
        row.update({"matched": True, "match_type": "rule", "match_target_type": "journal_entry",
                    "match_target_id": je["id"], "match_target_doc_no": je.get("doc_no"), "match_confidence": 1.0,
                    "match_reason": f"aturan: {rule['name']}", "rule_id": rule["id"]})
        hits[rule["id"]] = hits.get(rule["id"], 0) + 1
        applied += 1
    # P1-7 / L-43: optimistic lock — sesi yang berubah sejak dibaca → 409 (jurnal di atas idempoten per baris: terapkan
    # ulang memakai jurnal yang sama, tidak dobel)
    await save_rows(session)
    for rid, n in hits.items():
        await db.bank_recon_rules.update_one({"id": rid}, {"$inc": {"hit_count": n}, "$set": {"last_hit_at": _now()}})
    await audit_log(user_id=user["id"], entity_type="bank_recon_session", entity_id=session_id, action="apply_rules",
                    after={"applied": applied})
    return {"applied": applied, "proposals": preview}


async def reverse_rule_journal(row: dict, *, user: dict, session_id: Optional[str] = None) -> None:
    """Dipanggil saat baris hasil aturan dilepas: jurnal aturan dibalik agar tidak tertinggal — KECUALI jurnal itu masih
    dipakai sesi lain (baris fisik sama di rekening koran tumpang tindih, L-43): jurnalnya milik pasangan di sesi itu."""
    if row.get("match_type") != "rule" or not row.get("match_target_id"):
        return
    from services._finance.journals import reverse_journal
    db = get_db()
    je = await db.journal_entries.find_one({"id": row["match_target_id"]},
                                           {"reversed": 1, "reconciled_at": 1, "reconciled_session_id": 1})
    if je and session_id and (
            (je.get("reconciled_at") and je.get("reconciled_session_id") != session_id)
            or await db.bank_recon_sessions.find_one(
                {"id": {"$ne": session_id}, "deleted_at": None, "status": {"$in": ["pending", "committing", "committed"]},
                 "rows": {"$elemMatch": {"matched": True, "match_target_id": row["match_target_id"]}}}, {"_id": 1})):
        return
    if je and not je.get("reversed"):
        await reverse_journal(row["match_target_id"], user=user, reason="Lepas pasangan mutasi (aturan rekonsiliasi)",
                              allow_sources=(SOURCE,))
