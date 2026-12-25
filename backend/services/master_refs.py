"""Rujukan ke data master (audit data 2026-12-12: P2-3 / L-42, lanjutan S-21 / R6-03 & R2-04).

MongoDB tidak punya foreign key: dokumen yang merujuk vendor/item/toko/akun COA/metode bayar dulu hanya menyimpan string
— id salah ketik, master terhapus atau nonaktif tetap diterima, lalu laporan/jurnal diam-diam kehilangan baris. Satu
pintu untuk dua arah:

- TULIS (`require_ref` / `require_refs` / `check_master_refs`): id rujukan harus ADA, belum dihapus (`deleted_at`) dan
  AKTIF (`active` bukan False). Akun COA yang diposting juga harus postable (bukan header) dan berjenis sah
  (`services/coa_classification.py`). Master lain yang merujuk master (item → kategori, toko → brand, metode bayar →
  akun/rekening, …) diperiksa lewat `MASTER_REFS` — hanya field yang diubah, sehingga data lama yang rujukannya sudah
  rusak tetap bisa diedit field lainnya.
- HAPUS (`ensure_deletable`, RESTRICT): master yang masih dirujuk dokumen/master AKTIF ditolak 409 `MASTER_IN_USE`
  dengan alasan per rujukan; pakai nonaktifkan (`active=false`). Rujukan lintas domain dibaca lewat fungsi modul
  pemiliknya (procurement, payment, jurnal berulang); master lain & pemetaan akun dibaca langsung (koleksi shared).
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator, Iterable, Optional

from core.db import get_db
from core.exceptions import ConflictError, ValidationError

LABEL: dict[str, str] = {
    "vendors": "Vendor", "items": "Item", "outlets": "Toko", "chart_of_accounts": "Akun COA",
    "payment_methods": "Metode bayar", "bank_accounts": "Rekening bank", "brands": "Brand", "categories": "Kategori",
    "tax_codes": "Kode pajak", "regions": "Wilayah", "groups": "Group", "employees": "Karyawan",
}

# koleksi master → {field: (koleksi rujukan, harus akun postable?)}
MASTER_REFS: dict[str, dict[str, tuple[str, bool]]] = {
    "brands": {"group_id": ("groups", False)},
    "outlets": {"brand_id": ("brands", False), "group_id": ("groups", False), "region_id": ("regions", False)},
    "items": {"category_id": ("categories", False), "default_vendor_id": ("vendors", False),
              "contra_account_id": ("chart_of_accounts", True)},
    "categories": {"parent_id": ("categories", False), "gl_account_id": ("chart_of_accounts", True)},
    "vendors": {"tax_code_id": ("tax_codes", False), "region_id": ("regions", False)},
    "employees": {"brand_id": ("brands", False)},
    "chart_of_accounts": {"tax_code_id": ("tax_codes", False)},
    "tax_codes": {"gl_account_payable_id": ("chart_of_accounts", True),
                  "gl_account_receivable_id": ("chart_of_accounts", True)},
    "payment_methods": {"bank_account_id": ("bank_accounts", False), "gl_account_id": ("chart_of_accounts", True)},
    "bank_accounts": {"gl_account_id": ("chart_of_accounts", True), "outlet_id": ("outlets", False)},
}

_PROJ = {"_id": 0, "id": 1, "code": 1, "name": 1, "full_name": 1, "active": 1, "deleted_at": 1, "is_postable": 1,
         "type": 1, "status": 1, "brand_id": 1, "gl_account_id": 1}


def bank_gl_account(ba: dict, *, field: str = "bank_account_id") -> str:
    """Akun buku besar rekening. Kosong → ditolak dengan cara memperbaikinya (UAT M-390) — dulu Payment, payment run,
    analisis rekonsiliasi & metode bayar diam-diam memakai bank utama sehingga saldo dua bank sama-sama keliru."""
    if not ba.get("gl_account_id"):
        name = ba.get("name") or ba.get("code") or ba.get("account_number") or ba.get("id")
        raise ValidationError(f"Rekening {name} belum ditautkan ke akun buku besar (Akun GL), jadi transaksinya tidak "
                              "bisa dicatat — isi Akun GL di Kas & Bank › Rekening atau Master Data › Bank accounts, "
                              "lalu ulangi", field=field, code="ACCOUNT_GL_MISSING")
    return ba["gl_account_id"]


_CASH_TYPES = ("cash", "petty_cash")


async def check_account_gl_free(acc: dict, before: Optional[dict] = None) -> None:
    """Satu akun GL = satu rekening bank/e-wallet: saldo buku rekening = saldo akunnya, jadi dua bank yang berbagi akun
    menampilkan saldo gabungan yang sama dan tidak bisa direkonsiliasi. Kas & kas kecil toko yang BERBEDA boleh berbagi
    (bagan akun bawaan hanya punya satu akun Kas dan satu Petty Cash untuk semua toko; tokonya ada di baris jurnal).
    Hanya dicek saat akunnya dipilih/diganti atau rekening diaktifkan lagi — data lama yang sudah kembar tetap bisa disunting."""
    gl = acc.get("gl_account_id")
    if not gl or acc.get("active") is False or (
            before and before.get("gl_account_id") == gl and before.get("active") is not False):
        return
    cash = (acc.get("type") or "bank") in _CASH_TYPES
    async for o in get_db().bank_accounts.find({"gl_account_id": gl, "deleted_at": None, "active": {"$ne": False},
                                                "id": {"$ne": acc.get("id")}}, {"_id": 0}):
        if cash and (o.get("type") or "bank") in _CASH_TYPES and (o.get("outlet_id") or None) != (acc.get("outlet_id") or None):
            continue
        raise ValidationError(f"Akun GL ini sudah dipakai rekening {o.get('name') or o.get('code')} ({o.get('code')}) — saldo dua "
                              "rekening akan tercampur. Pilih akun lain, atau buat akun baru di Master Data › COA",
                              field="gl_account_id", code="ACCOUNT_GL_SHARED")


@asynccontextmanager
async def account_gl_slot(acc: dict, before: Optional[dict] = None) -> AsyncIterator[None]:
    """Cek `check_account_gl_free` + simpan rekening tanpa celah: dua orang yang memilih akun GL yang sama bersamaan → yang
    kedua melihat rekening yang pertama. Bukan index unik: data lama yang sudah berbagi akun masih sah tersimpan."""
    from core.claims import short_lock
    async with short_lock(f"bank_gl:{acc.get('gl_account_id')}", field="gl_account_id",
                          message="Akun GL ini sedang dipakai pengguna lain untuk rekening — coba lagi"):
        await check_account_gl_free(acc, before)
        yield


def vendor_bank_no(v: dict) -> Optional[str]:
    """No. rekening vendor (UAT M-389). `bank_account_no` = nama baku (Master Data & impor); dua nama lain = hasil impor
    lama yang tidak pernah terbaca di layar."""
    if "bank_account_no" in v:
        return v["bank_account_no"] or None
    return v.get("bank_account_number") or v.get("bank_account") or None


async def require_refs(coll: str, ids: Iterable, *, field: str, postable: bool = False) -> dict[str, dict]:
    """Semua id di `ids` (yang terisi) harus ada, belum dihapus & aktif di `coll`. Mengembalikan {id: dokumen}."""
    from services.coa_classification import TYPES_HELP, is_classified
    wanted = [i for i in dict.fromkeys(ids or []) if i not in (None, "")]
    if not wanted:
        return {}
    label = LABEL.get(coll, coll)
    bad = next((i for i in wanted if not isinstance(i, str)), None)
    if bad is not None:
        raise ValidationError(f"{label}: id rujukan harus teks", field=field, code="REF_INVALID")
    docs = {d["id"]: d async for d in get_db()[coll].find({"id": {"$in": wanted}}, _PROJ)}
    for i in wanted:
        d = docs.get(i)
        if not d or d.get("deleted_at"):
            raise ValidationError(f"{label} tidak ditemukan (id {i})", field=field, code="REF_NOT_FOUND")
        name = d.get("code") or d.get("name") or d.get("full_name") or i
        if d.get("active") is False or d.get("status") == "terminated":
            raise ValidationError(f"{label} {name} nonaktif — aktifkan dulu atau pilih yang lain", field=field,
                                  code="REF_INACTIVE")
        if postable and d.get("is_postable") is False:
            raise ValidationError(f"Akun {name} adalah akun header (tidak bisa diposting)", field=field,
                                  code="COA_NOT_POSTABLE")
        if postable and not is_classified(d):
            raise ValidationError(f"Akun {name} belum berjenis sah ({TYPES_HELP}) — lengkapi di Master Data › COA",
                                  field=field, code="COA_UNCLASSIFIED")
    return docs


async def require_ref(coll: str, ref_id: Optional[str], *, field: str, postable: bool = False) -> Optional[dict]:
    """Satu rujukan opsional: kosong → None; terisi → wajib ada & aktif (lihat `require_refs`)."""
    if ref_id in (None, ""):
        return None
    return (await require_refs(coll, [ref_id], field=field, postable=postable))[ref_id]


async def known_id(coll: str, ref_id: Optional[str]) -> Optional[str]:
    """`ref_id` bila masternya ada (belum dihapus; nonaktif boleh), selain itu None. Untuk data LAMA yang rujukannya
    rusak: jurnal bertoko tak dikenal hilang dari laporan per toko (M-475)."""
    if ref_id in (None, ""):
        return None
    d = await get_db()[coll].find_one({"id": ref_id, "deleted_at": None}, {"_id": 1})
    return ref_id if d else None


async def item_labels(ids: Iterable) -> dict[str, dict]:
    """{id barang: {name, unit}} untuk TAMPILAN dokumen (M-125) — barang nonaktif/terhapus ikut, dokumen lama tetap terbaca."""
    wanted = list({i for i in ids or [] if isinstance(i, str) and i})
    if not wanted:
        return {}
    cur = get_db().items.find({"id": {"$in": wanted}}, {"_id": 0, "id": 1, "name": 1, "unit_default": 1})
    return {d["id"]: {"name": d.get("name"), "unit": d.get("unit_default")} async for d in cur}


async def check_master_refs(coll: str, payload: dict, before: Optional[dict] = None) -> dict:
    """Validasi rujukan pada tulis Master Data (field yang berubah saja) + klasifikasi COA. Mengembalikan payload."""
    if coll == "chart_of_accounts":
        from services.coa_classification import check_coa_write
        await check_coa_write(payload, before=before)
    for field, (target, postable) in MASTER_REFS.get(coll, {}).items():
        val = payload.get(field)
        if val in (None, "") or (before is not None and before.get(field) == val):
            continue
        if coll == target and before is not None and val == before.get("id"):
            raise ValidationError("Tidak boleh merujuk dirinya sendiri", field=field)
        await require_ref(target, val, field=field, postable=postable)
    return payload


async def _count(coll: str, q: dict) -> int:
    return await get_db()[coll].count_documents({**q, "deleted_at": None})


async def _gl_mapping_keys(coa_id: str) -> list[str]:
    s = await get_db().system_settings.find_one({"key": "gl_mapping"}, {"_id": 0, "value": 1}) or {}
    keys = []
    for k, v in (s.get("value") or {}).items():
        if v == coa_id or (isinstance(v, dict) and coa_id in v.values()):
            keys.append(k)
    return keys


async def references_to(coll: str, doc_id: str) -> list[str]:
    """Alasan master `doc_id` masih dipakai (kosong = boleh dihapus). Hanya dokumen/master AKTIF yang dihitung."""
    out: list[str] = []

    def add(n: int, what: str) -> None:
        if n:
            out.append(f"{n} {what}")

    if coll == "brands":
        add(await _count("outlets", {"brand_id": doc_id}), "toko")
    elif coll == "outlets":
        from services.procurement_service import open_documents_for
        add(await _count("employees", {"outlet_id": doc_id, "status": {"$ne": "terminated"}}), "karyawan aktif")
        add(await _count("bank_accounts", {"outlet_id": doc_id}), "rekening bank")
        docs = await open_documents_for(outlet_id=doc_id)
        add(docs["pr"], "PR terbuka")
        add(docs["po"], "PO aktif")
    elif coll == "categories":
        add(await _count("items", {"category_id": doc_id}), "item")
        add(await _count("categories", {"parent_id": doc_id}), "sub-kategori")
    elif coll == "items":
        from services.procurement_service import open_documents_for
        docs = await open_documents_for(item_id=doc_id)
        add(docs["pr"], "PR terbuka")
        add(docs["po"], "PO aktif")
    elif coll == "vendors":
        add(await _count("items", {"default_vendor_id": doc_id}), "item (vendor default)")
    elif coll == "chart_of_accounts":
        from services.payment_service import open_payments_using
        from services.recurring_journal_service import templates_using_account
        add(await _count("chart_of_accounts", {"parent_id": doc_id}), "sub-akun")
        for c, f, what in (("categories", "gl_account_id", "kategori"), ("payment_methods", "gl_account_id", "metode bayar"),
                           ("bank_accounts", "gl_account_id", "rekening bank"), ("items", "contra_account_id", "item"),
                           ("tax_codes", "gl_account_payable_id", "kode pajak"),
                           ("tax_codes", "gl_account_receivable_id", "kode pajak")):
            add(await _count(c, {f: doc_id}), what)
        from services.petty_cash_rules import list_categories
        used = [c["name"] for c in await list_categories() if c["active"] and c["gl_account_id"] == doc_id]
        if used:
            out.append(f"kategori kas kecil ({', '.join(used[:5])})")
        keys = await _gl_mapping_keys(doc_id)
        if keys:
            out.append(f"pemetaan akun ({', '.join(sorted(keys)[:5])})")
        add(await templates_using_account(doc_id), "jurnal berulang aktif")
        add(await open_payments_using(gl_account_id=doc_id), "payment terbuka")
    elif coll == "payment_methods":
        from services.payment_service import open_payments_using
        add(await open_payments_using(payment_method_id=doc_id), "payment terbuka")
    elif coll == "bank_accounts":
        from services.payment_service import open_payments_using
        add(await _count("payment_methods", {"bank_account_id": doc_id}), "metode bayar")
        add(await open_payments_using(bank_account_id=doc_id), "payment terbuka")
    elif coll == "tax_codes":
        add(await _count("vendors", {"tax_code_id": doc_id}), "vendor")
        add(await _count("chart_of_accounts", {"tax_code_id": doc_id}), "akun COA")
    elif coll == "employees":   # M-341: kasbon, payroll & pengajuan karyawan tidak boleh kehilangan pemiliknya
        from services import self_service
        from services._hr.advances import describe_open_advances
        from services._hr_payroll import reads as payroll
        kasbon = await describe_open_advances(doc_id)
        if kasbon:
            out.append(kasbon)
        add(await payroll.count_cycles(employee=doc_id, status_not="cancelled"), "payroll")
        add(await self_service.count_open_reimbursements(doc_id), "reimburse belum dibayar")
    return out


async def guard_employee_exit(before: dict, patch: dict, *, confirmed: bool) -> Optional[str]:
    """M-341: karyawan berkasbon tidak bisa diam-diam dinonaktifkan / ditandai keluar. Payroll bulan keluarnya memotong sisa
    kasbon sebesar gajinya cukup; selebihnya harus ditagih. Tanpa konfirmasi → 409 berisi sisa kasbon; dengan konfirmasi
    → kalimat alasan untuk jejak audit."""
    leaving = (patch.get("status") == "terminated" and before.get("status") != "terminated") \
        or (patch.get("active") is False and before.get("active") is not False)
    if not leaving:
        return None
    from services._hr.advances import describe_open_advances
    kasbon = await describe_open_advances(before["id"])
    if not kasbon:
        return None
    if not confirmed:
        raise ConflictError(
            f"{before.get('full_name') or 'Karyawan'} masih punya {kasbon}. Payroll bulan keluarnya memotong seluruh sisa kasbon "
            "sebesar gajinya cukup, jadi isi juga Tanggal Keluar. Bila payroll bulan itu sudah diposting atau gajinya tidak "
            "cukup, HR menagih sisanya dan mencatat pelunasannya di SDM › Kasbon, bagian Jadwal Cicilan.",
            code="EMPLOYEE_HAS_ADVANCE", field="status")
    return f"Dinonaktifkan dengan sadar walau masih punya {kasbon}"


async def guard_account_off(before: dict, patch: dict, *, confirmed: bool) -> Optional[str]:
    """Akun COA yang masih dipakai tidak bisa diam-diam dimatikan / dijadikan akun header: transaksi yang memakainya langsung
    ditolak. Tanpa konfirmasi → 409 `ACCOUNT_IN_USE` berisi pemakainya; dengan konfirmasi → kalimat untuk jejak audit."""
    if not any(patch.get(f) is False and before.get(f) is not False for f in ("active", "is_postable")):
        return None
    used = await references_to("chart_of_accounts", before["id"])
    if not used:
        return None
    if not confirmed:
        raise ConflictError(
            f"Akun {before.get('code')} {before.get('name') or ''} masih dipakai: {'; '.join(used)}. Bila dinonaktifkan, transaksi "
            "yang memakainya ditolak sampai akunnya diganti.", code="ACCOUNT_IN_USE", field="active")
    return f"Dinonaktifkan dengan sadar walau masih dipakai: {'; '.join(used)}"


async def ensure_deletable(coll: str, doc_id: str) -> None:
    """RESTRICT: tolak hapus master yang masih dirujuk dokumen/master aktif (409 MASTER_IN_USE)."""
    reasons = await references_to(coll, doc_id)
    if reasons and coll == "employees":
        raise ConflictError(f"Karyawan tidak bisa dihapus karena masih punya {'; '.join(reasons)}. Riwayatnya harus tetap "
                            "ada — selesaikan kasbonnya, lalu ubah status menjadi Terminated (keluar).",
                            code="MASTER_IN_USE")
    if reasons:
        raise ConflictError(f"{LABEL.get(coll, coll)} masih dipakai: {'; '.join(reasons)} — pindahkan/selesaikan dulu "
                            "atau nonaktifkan (active=false)", code="MASTER_IN_USE")
