"""Akun GL tiap barang urgent purchase (UAT M-247). Hanya membaca data master; dokumen ditulis `outlet_service`.

Toko tidak memilih akun, dan penyetuju dulu tidak punya tempat mengisinya, sehingga dokumen dari layar selalu ditolak
"Item tanpa akun GL". Urutan sumber: pilihan penyetuju → akun pada barisnya → Akun GL kategori barang → saran akun yang
diterapkan pembuat dokumen. Akun yang terhapus, nonaktif, header, atau bukan akun belanja (kas, bank, piutang, kewajiban,
pendapatan: aturan kategori di Master Data, `master_service.spend_account_problem`) dianggap belum ada: penyetuju memilih
penggantinya.
"""
from __future__ import annotations

import re
from typing import Optional

from core.db import get_db
from core.exceptions import ValidationError
from core.money import read_cents
from services.coa_classification import is_classified
from services.master_refs import require_refs
from services.master_service import SPEND_ACCOUNT_TYPES, money_accounts, spend_account_problem

_COA = {"_id": 0, "id": 1, "code": 1, "name": 1, "name_id": 1, "type": 1, "is_postable": 1, "active": 1}


async def _usable(query: dict) -> list[dict]:
    """Akun yang cocok `query` dan boleh menjadi akun barang, urut kode."""
    money = await money_accounts()
    return [a async for a in get_db().chart_of_accounts.find({**query, "deleted_at": None}, _COA).sort("code", 1)
            if a.get("active") is not False and a.get("is_postable") is not False and is_classified(a)
            and not spend_account_problem(a, money)]


async def account_options() -> list[dict]:
    """Pilihan akun barang untuk penyetuju: hanya yang diterima `resolve_accounts`."""
    return [{"id": a["id"], "code": a.get("code"), "name": a.get("name_id") or a.get("name")}
            for a in await _usable({"type": {"$in": list(SPEND_ACCOUNT_TYPES)}})]


async def _category_accounts(items: list[dict]) -> list[Optional[str]]:
    """Akun GL kategori per baris. Dokumen lama tidak menyimpan `item_id` → cocokkan nama persis bila hanya satu barang."""
    db = get_db()
    proj = {"_id": 0, "id": 1, "name": 1, "category_id": 1}
    ids = [it["item_id"] for it in items if it.get("item_id")]
    master = {m["id"]: m async for m in db.items.find({"id": {"$in": ids}, "deleted_at": None}, proj)}
    cats: list[Optional[str]] = []
    for it in items:
        m = master.get(it.get("item_id"))
        if not it.get("item_id") and (it.get("name") or "").strip():
            same = await db.items.find({"name": {"$regex": f"^{re.escape(it['name'].strip())}$", "$options": "i"},
                                        "active": {"$ne": False}, "deleted_at": None}, proj).to_list(2)
            m = same[0] if len(same) == 1 else None
        cats.append((m or {}).get("category_id"))
    gl = {c["id"]: c.get("gl_account_id") async for c in db.categories.find(
        {"id": {"$in": [c for c in cats if c]}, "deleted_at": None}, {"_id": 0, "id": 1, "gl_account_id": 1})}
    return [gl.get(c) for c in cats]


async def suggested_accounts(up: dict) -> list[Optional[dict]]:
    """Per baris: {id, code, name, source} atau None bila belum ada akun yang bisa dipakai."""
    items = up.get("items") or []
    by_category = await _category_accounts(items)
    candidates = [[("item", it.get("gl_account_id")), ("category", cat), ("suggested", up.get("suggested_gl_id"))]
                  for it, cat in zip(items, by_category)]
    wanted = list({i for row in candidates for _, i in row if i})
    usable = {a["id"]: a for a in await _usable({"id": {"$in": wanted}})}
    out: list[Optional[dict]] = []
    for row in candidates:
        source, acc = next(((s, usable[i]) for s, i in row if i in usable), (None, None))
        out.append({"id": acc["id"], "code": acc.get("code"), "name": acc.get("name"), "source": source} if acc else None)
    return out


async def resolve_accounts(up: dict, chosen: Optional[list[dict]] = None) -> list[Optional[str]]:
    """Akun final per baris untuk jurnal. `chosen` = pilihan penyetuju [{index, gl_account_id}]. Baris bernominal tanpa akun
    → `ITEM_GL_REQUIRED` dengan nama barang dan cara mengisinya."""
    items = up.get("items") or []
    picked = {c["index"]: c["gl_account_id"] for c in chosen or []}
    if any(i >= len(items) for i in picked):
        raise ValidationError("Baris barang yang diisi akunnya tidak ada di dokumen ini. Muat ulang lalu coba lagi.",
                              field="item_accounts")
    refs = await require_refs("chart_of_accounts", picked.values(), field="item_accounts", postable=True)
    money = await money_accounts()
    for acc in refs.values():
        if problem := spend_account_problem(acc, money):    # S6: akun bank = jurnal debit dan kredit akun yang sama
            raise ValidationError(f"Akun {acc.get('code')} {acc.get('name')} {problem}. Pilih akun beban, HPP, atau persediaan "
                                  "untuk barangnya.", field="item_accounts", code="ITEM_GL_NOT_SPENDING")
    accounts = [picked.get(i) or (a or {}).get("id") for i, a in enumerate(await suggested_accounts(up))]
    missing = [it.get("name") or f"baris {i + 1}" for i, it in enumerate(items) if read_cents(it, "total") and not accounts[i]]
    if missing:
        more = f" dan {len(missing) - 5} barang lain" if len(missing) > 5 else ""
        raise ValidationError(
            f"Akun GL belum ada untuk: {', '.join(missing[:5])}{more}. Pilih akunnya di jendela Setujui Urgent Purchase, atau isi "
            "Akun GL pada kategori barang di Master Data.", field="item_accounts", code="ITEM_GL_REQUIRED")
    return accounts
