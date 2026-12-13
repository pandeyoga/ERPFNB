"""e-Faktur — Faktur Pajak Keluaran per dokumen + berkas impor Coretax (P1-1; audit data 2026-12-12 L-14).

Temuan yang ditutup: E-19 / A1-08 (faktur tanpa identitas pembeli, nomor faktur dibuat ERP & terbakar saat ekspor ulang,
penjualan toko dijadikan "faktur" ke KONSUMEN AKHIR), A1-22 (CSV memakai tarif 12 % tetap & memotong desimal), H-14 / KP-01
(format & aturan tidak bersumber). Aturan & format: `services/tax_rules_id.py` (bersumber; status per butir di
`docs/tax/VERIFIKASI_PAJAK_2026-12.md` — XML faktur & digunggung dicocokkan dengan template resmi DJP).

Alur:
  1. AR invoice ber-PPN terbit (`_ar.invoice.mark_sent`) saat entitas PKP → identitas pembeli divalidasi (NPWP 16 digit,
     atau NIK/paspor bila tanpa NPWP; nama & alamat) SEBELUM jurnal, lalu SATU dokumen `tax_invoices` per invoice
     (unik source_type+source_id) dengan nomor rujukan internal `doc_no` FK-YYYY-NNNNN. Itu BUKAN nomor seri faktur pajak:
     sejak 2025 NSFP 17 digit diberikan DJP (Coretax) saat faktur diunggah & ditandatangani.
  2. Preview tidak menulis apa pun (tidak membuat dokumen, tidak memakai nomor). Ekspor membuat berkas impor sesuai Profil
     Pajak (XML Coretax `TaxInvoiceBulk` bawaan, atau CSV e-Faktur lama), menyimpan isi berkas di job ekspor (bisa diunduh
     ulang), dan menandai dokumen `exported`. Ekspor ulang memakai dokumen & rujukan yang SAMA.
  3. NSFP dari Coretax dicatat per dokumen (`record_nsfp`) → status `approved` (NSFP unik).
Penjualan toko ber-PPN (`daily_sales.tax_type == "ppn"`) = faktur digunggung pedagang eceran → rekap tanpa nomor & tanpa
identitas pembeli → XML SPT PPN Lampiran I.A.5 `RetailInvoiceBulk` (template resmi DJP) + CSV kerja. Masukan = daftar rekonsiliasi GR (nomor faktur
vendor); di Coretax faktur masukan sudah tersedia di akun pembeli. Entitas non-PKP → 409 ENTITY_NOT_PKP, profil belum
diatur → 409 TAX_PROFILE_MISSING.
"""
from __future__ import annotations

import io
import logging
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError, require_fields
from core.money import cents_to_float, dual, from_cents, legacy_to_cents, read_cents, sen_field, sum_cents, to_cents
from services._money.spec import mark as money_mark
from utils.mongo_regex import prefix_match
from models.efaktur import make_export_job
from services import tax_profile_service as tps
from services import tax_rules_id as rules

logger = logging.getLogger("aurora.efaktur")

FK_SERIES = {"code": "FK", "prefix": "FK", "format": "FK-{YYYY}-{0000}", "padding": 5, "reset": "yearly"}
JOB_TYPES = ("keluaran", "masukan", "all")
_NSFP_RE = re.compile(r"^\d{16,17}$")   # 17 digit Coretax; 16 digit faktur e-Faktur lama (010.000-26.00000001)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _job_type(job_type: Optional[str]) -> str:
    jt = job_type or "keluaran"
    if jt not in JOB_TYPES:
        raise ValidationError(f"job_type: {', '.join(JOB_TYPES)}", field="job_type")
    return jt


# ──────────────────────────────────────────
# 1. IDENTITAS
# ──────────────────────────────────────────

async def get_company_tax_info() -> dict:
    """Identitas pajak entitas (Profil Pajak hari ini; tanpa nilai palsu — kosong bila belum diisi)."""
    from core.clock import today_str
    p = await tps.resolve(today_str())
    if p:
        return {"npwp": p.get("npwp") or "", "nitku": p.get("nitku") or "", "name": p.get("pkp_name") or "",
                "address": p.get("pkp_address") or "", "is_pkp": bool(p.get("is_pkp")), "configured": True,
                "efaktur_format": p.get("efaktur_format")}
    legacy = await tps._legacy_identity()
    return {"npwp": rules.normalize_npwp(legacy["npwp"]) or "", "nitku": "", "name": legacy["name"] or "",
            "address": legacy["address"] or "", "is_pkp": None, "configured": False, "efaktur_format": None}


def buyer_block(buyer: dict) -> tuple[dict, list[str]]:
    """Identitas pembeli → kolom Coretax (BuyerTin/BuyerDocument/BuyerDocumentNumber/BuyerIDTKU) + daftar masalah.
    NPWP 16 digit → TIN; tanpa NPWP → NIK (National ID, BuyerTin 0000000000000000) atau paspor. Nama & alamat wajib."""
    buyer = buyer or {}
    issues: list[str] = []
    npwp = rules.normalize_npwp(buyer.get("npwp"))
    nik = rules.valid_nik(buyer.get("nik"))
    passport = str(buyer.get("passport") or "").strip()
    if buyer.get("npwp") and not npwp and rules.digits(buyer.get("npwp")).strip("0"):
        issues.append("NPWP pembeli harus 15/16 digit")
    blk = {"buyer_tin": rules.EMPTY_TIN, "buyer_document": "", "buyer_document_number": "", "buyer_idtku": ""}
    if npwp:
        nitku = rules.nitku_for(npwp, buyer.get("nitku"))
        if buyer.get("nitku") and not nitku:
            issues.append("NITKU pembeli harus 22 digit dan diawali NPWP pembeli")
        blk.update(buyer_tin=npwp, buyer_document="TIN", buyer_idtku=nitku or f"{npwp}{rules.NITKU_PUSAT_SUFFIX}")
    elif nik:
        blk.update(buyer_document="National ID", buyer_document_number=nik, buyer_idtku=rules.NITKU_PUSAT_SUFFIX)
    elif passport:
        blk.update(buyer_document="Passport", buyer_document_number=passport, buyer_idtku=rules.NITKU_PUSAT_SUFFIX)
    else:
        if buyer.get("nik"):
            issues.append("NIK pembeli harus 16 digit")
        issues.append("Identitas pembeli wajib: NPWP, atau NIK/paspor bila pembeli tidak ber-NPWP")
    name = str(buyer.get("name") or "").strip()
    address = str(buyer.get("address") or "").strip()
    if not name:
        issues.append("Nama pembeli wajib")
    if not address or address == "-":
        issues.append("Alamat pembeli wajib")
    blk.update(buyer_name=name, buyer_address=address, buyer_email=str(buyer.get("email") or "").strip(),
               buyer_country=rules.CORETAX_COUNTRY_INDONESIA)
    return blk, issues


# ──────────────────────────────────────────
# 2. DOKUMEN FAKTUR KELUARAN (per AR invoice)
# ──────────────────────────────────────────

def _ln_cents(ln: dict, field: str, fallback: Optional[str] = None) -> int:
    """Nominal baris invoice dalam sen (`<field>_sen` atau rupiah lama); `fallback` bila field tidak ada di baris."""
    if fallback and field not in ln and sen_field(field) not in ln:
        field = fallback
    return read_cents(ln, field)


def _faktur_lines(invoice: dict) -> list[dict]:
    """Baris faktur dari baris AR invoice ber-PPN. P3/F5 (ADR-0012): nominal ditulis ganda sen + cermin rupiah; angka
    pajak (DPP, DPP nilai lain, PPN per baris) apa adanya dari `tax_rules_id.compute_ppn_document` di invoice."""
    out = []
    for ln in invoice.get("lines") or []:
        if _ln_cents(ln, "ppn") <= 0 and not ln.get("dpp_method"):
            continue   # baris tanpa PPN (bukan BKP/JKP) tidak masuk faktur
        out.append({
            "no": len(out) + 1, "opt": rules.CORETAX_OPT.get(ln.get("goods_or_service") or "barang", "A"),
            "code": rules.CORETAX_DEFAULT_GOODS_CODE, "name": str(ln.get("description") or "Barang/Jasa")[:500],
            "unit": rules.CORETAX_DEFAULT_UNIT, **dual("price", _ln_cents(ln, "unit_price")),
            "qty": float(ln.get("qty") or 0), **dual("discount", _ln_cents(ln, "discount")),
            **dual("tax_base", _ln_cents(ln, "dpp_faktur", "dpp")),
            **dual("other_tax_base", _ln_cents(ln, "dpp_nilai_lain", "dpp")),
            "vat_rate_pct": round(float(ln.get("ppn_rate") or 0) * 100, 4), **dual("vat", _ln_cents(ln, "ppn")),
        })
    return out


async def prepare_ar_faktur(invoice: dict, buyer: dict) -> Optional[dict]:
    """Bangun (belum simpan) dokumen faktur untuk AR invoice ber-PPN. None bila Profil Pajak belum diatur (invoice lama /
    transisi — e-Faktur masa itu ditolak 409 dan E-19 melaporkannya). Non-PKP → 409; identitas pembeli kurang → 400."""
    d = str(invoice.get("invoice_date") or "")[:10]
    profile = await tps.resolve(d)
    if not profile:
        return None
    if not profile.get("is_pkp"):
        raise ConflictError("Entitas bukan PKP pada tanggal invoice — tidak boleh memungut PPN / menerbitkan faktur",
                            code="ENTITY_NOT_PKP", field="invoice_date")
    if not profile.get("npwp"):
        raise ConflictError("NPWP entitas PKP belum diisi di Profil Pajak", code="TAX_PROFILE_MISSING", field="npwp")
    terms = invoice.get("ppn_terms")
    if not terms:
        # invoice lama: PPN dihitung 12 % × harga penuh tanpa metode DPP (E-41) — butuh koreksi, bukan faktur otomatis
        raise ValidationError("Invoice ber-PPN tanpa ketentuan PPN (dibuat sebelum P1-1, PPN = tarif × harga penuh) — "
                              "koreksi lewat credit note/invoice baru atau keputusan konsultan pajak",
                              code="LEGACY_PPN_TERMS", field="lines")
    blk, issues = buyer_block(buyer)
    if issues:
        raise ValidationError("Faktur Pajak: " + "; ".join(issues), field="customer_npwp")
    lines = _faktur_lines(invoice)
    dpp = legacy_to_cents(terms["dpp"]) if "dpp" in terms else sum(ln["tax_base_sen"] for ln in lines)
    dpp_nl = legacy_to_cents(terms["dpp_nilai_lain"]) if "dpp_nilai_lain" in terms \
        else sum(ln["other_tax_base_sen"] for ln in lines)
    ppn = read_cents(invoice, "tax_amount")
    return {
        "faktur_type": "keluaran", "source_type": "ar_invoice", "source_id": invoice["id"],
        "source_no": invoice.get("invoice_no"), "tanggal_faktur": d, "period": d[:7],
        "kode_transaksi": terms.get("kode_transaksi"),
        "dpp_method": terms.get("dpp_method"), "ppn_rate": terms.get("rate"),
        "seller": {"npwp": profile["npwp"], "nitku": profile.get("nitku"), "name": profile.get("pkp_name"),
                   "address": profile.get("pkp_address")},
        "buyer": blk, "lines": lines, **dual("dpp", dpp), **dual("dpp_nilai_lain", dpp_nl), **dual("ppn", ppn),
        **dual("ppnbm", 0), **dual("total", dpp + ppn), "outlet_id": invoice.get("outlet_id"),
        "customer_id": invoice.get("customer_id"), **money_mark("tax_invoices"),
    }


async def _ensure_series() -> None:
    await get_db().number_series.update_one({"code": FK_SERIES["code"]}, {"$setOnInsert": {
        **FK_SERIES, "id": str(uuid.uuid4()), "current_value": 0, "deleted_at": None}}, upsert=True)


async def ensure_ar_faktur(faktur: dict, *, user_id: Optional[str]) -> dict:
    """Simpan dokumen faktur sekali per invoice (idempoten). Nomor rujukan FK dipakai hanya saat dokumen benar dibuat."""
    from pymongo.errors import DuplicateKeyError
    from utils.number_series import next_doc_no
    db = get_db()
    key = {"source_type": faktur["source_type"], "source_id": faktur["source_id"], "deleted_at": None}
    existing = await db.tax_invoices.find_one(key)
    if existing:
        return existing
    await _ensure_series()
    now = _now()
    doc = {**faktur, "id": str(uuid.uuid4()), "doc_no": await next_doc_no(FK_SERIES["code"]), "nsfp": None,
           "status": "draft", "export_jobs": [], "created_at": now, "updated_at": now, "deleted_at": None,
           "created_by": user_id, **money_mark("tax_invoices")}   # `faktur` dari prepare_ar_faktur: sudah ber-sen
    try:
        await db.tax_invoices.insert_one(doc)
    except DuplicateKeyError:   # klik ganda menerbitkan invoice yang sama — dokumen pemenang dipakai
        return await db.tax_invoices.find_one(key)
    return doc


async def list_tax_invoices(*, period: Optional[str] = None, status: Optional[str] = None,
                            page: int = 1, per_page: int = 50) -> tuple[list, dict]:
    q: dict = {"deleted_at": None}
    if period:
        q["period"] = period
    if status:
        q["status"] = status
    db = get_db()
    skip = (page - 1) * per_page
    items = await db.tax_invoices.find(q).sort([("tanggal_faktur", -1), ("doc_no", -1)]).skip(skip).limit(per_page) \
        .to_list(per_page)
    return [serialize(i) for i in items], {"page": page, "per_page": per_page,
                                           "total": await db.tax_invoices.count_documents(q)}


async def record_nsfp(tax_invoice_id: str, payload: dict, *, user: dict) -> dict:
    """Catat NSFP yang diberikan Coretax (17 digit) → status approved. NSFP unik; hanya faktur yang sudah diekspor."""
    from core.claims import claim_transition
    require_fields(payload, "nsfp")
    nsfp = rules.digits(payload.get("nsfp"))
    if not _NSFP_RE.match(nsfp):
        raise ValidationError("NSFP harus 17 digit (Coretax) — atau 16 digit untuk faktur e-Faktur lama", field="nsfp")
    db = get_db()
    doc = await db.tax_invoices.find_one({"id": tax_invoice_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Faktur pajak")
    dup = await db.tax_invoices.find_one({"nsfp": nsfp, "id": {"$ne": tax_invoice_id}, "deleted_at": None})
    if dup:
        raise ConflictError(f"NSFP sudah tercatat pada {dup.get('doc_no')}", code="NSFP_DUPLICATE", field="nsfp")
    approved_date = str(payload.get("approved_date") or "")[:10] or None
    out = await claim_transition("tax_invoices", tax_invoice_id, ["exported"], "approved",
                                 set_fields={"nsfp": nsfp, "nsfp_recorded_by": user.get("id"),
                                             "nsfp_recorded_at": _now(), "approved_date": approved_date},
                                 message="NSFP hanya dicatat untuk faktur berstatus exported (sudah diunggah ke "
                                         "Coretax) dan belum punya NSFP")
    from core.audit import log as audit_log
    await audit_log(user_id=user.get("id"), entity_type="tax_invoice", entity_id=tax_invoice_id, action="record_nsfp",
                    before={"status": doc.get("status"), "nsfp": doc.get("nsfp")},
                    after={"status": "approved", "nsfp": nsfp})
    return serialize(out)


# ──────────────────────────────────────────
# 3. DATASET (preview & ekspor; preview TIDAK menulis)
# ──────────────────────────────────────────

def _row(doc: dict) -> dict:
    b = doc.get("buyer") or {}
    return {"id": doc["id"], "ref": doc.get("doc_no"), "faktur_no": doc.get("nsfp"), "nsfp": doc.get("nsfp"),
            "source_type": doc.get("source_type"), "source_id": doc.get("source_id"), "source_no": doc.get("source_no"),
            "status": doc.get("status"), "tanggal_faktur": doc.get("tanggal_faktur"),
            "kode_transaksi": doc.get("kode_transaksi"), "npwp_pembeli": b.get("buyer_tin"),
            "buyer_document": b.get("buyer_document"), "nama_pembeli": b.get("buyer_name"),
            "dpp": cents_to_float(read_cents(doc, "dpp")), "dpp_nilai_lain": cents_to_float(read_cents(doc, "dpp_nilai_lain")),
            "ppn": cents_to_float(read_cents(doc, "ppn")), "validation_issues": []}


async def _keluaran_docs(period: str) -> list[dict]:
    return await get_db().tax_invoices.find(
        {"period": period, "faktur_type": "keluaran", "deleted_at": None, "status": {"$ne": "cancelled"}}
    ).sort([("tanggal_faktur", 1), ("doc_no", 1)]).to_list(10000)


async def _missing_faktur(period: str, docs: list[dict]) -> list[dict]:
    """AR invoice ber-PPN yang terbit tanpa dokumen faktur (data lama / sebelum Profil Pajak diatur) — E-19."""
    from services._ar.invoice import list_ppn_invoices
    have = {d.get("source_id") for d in docs if d.get("source_type") == "ar_invoice"}
    return [{"invoice_id": i["id"], "invoice_no": i.get("invoice_no"), "invoice_date": i.get("invoice_date"),
             "ppn": cents_to_float(read_cents(i, "tax_amount"))}
            for i in await list_ppn_invoices(period) if i["id"] not in have]


async def build_digunggung(period: str) -> list[dict]:
    """Penjualan toko ber-PPN (pedagang eceran) — rekap tanpa nomor/identitas pembeli; PPN tercatat vs hitung aturan."""
    rows = []
    async for sale in get_db().daily_sales.find({
        "sales_date": prefix_match(period), "status": "validated", "deleted_at": None,
        # POS-02/FIN-18: restoran = PBJT daerah, bukan PPN — hanya outlet yang diatur sales_tax_type='ppn'.
        "tax_type": "ppn",
    }):
        harga = rules.round_rupiah(from_cents(sum_cents(read_cents(b, "amount") for b in sale.get("revenue_buckets") or [])))
        if harga <= 0:
            continue
        d = str(sale.get("sales_date") or "")[:10]
        calc = rules.compute_ppn_document([harga], rules.ppn_terms(d))
        recorded_sen = read_cents(sale, "tax_amount")
        recorded = cents_to_float(recorded_sen)
        ppn_aturan_sen = to_cents(calc["ppn"])
        issues = []
        if abs(recorded_sen - ppn_aturan_sen) >= to_cents(1):   # selisih ≥ Rp 1
            issues.append(f"PPN tercatat {recorded:,.0f} ≠ PPN aturan {cents_to_float(ppn_aturan_sen):,.0f} "
                          f"({calc['dpp_method']}, kode {calc['kode_transaksi']})")
        rows.append({"source_type": "daily_sales", "source_id": sale["id"], "tanggal": d,
                     "serial_no": sale.get("doc_no") or sale["id"],
                     "goods_service_opt": rules.CORETAX_OPT.get(sale.get("goods_or_service") or "barang", "A"),
                     # money-ok: kalkulator pajak, golden F5 (Decimal hasil compute_ppn_document → tampilan)
                     "outlet_id": sale.get("outlet_id"), "harga_jual": float(harga),
                     # money-ok: kalkulator pajak, golden F5 (Decimal hasil compute_ppn_document → tampilan)
                     "dpp_nilai_lain": float(calc["dpp_nilai_lain"]), "ppn_aturan": float(calc["ppn"]),
                     "ppn_tercatat": recorded, "validation_issues": issues})
    return rows


async def build_masukan_dataset(period: str) -> list[dict]:
    """Faktur Masukan = daftar rekonsiliasi GR terposting (nomor faktur = milik VENDOR, tidak dibuat di sini)."""
    db = get_db()
    company = await get_company_tax_info()
    rows = []
    async for gr in db.goods_receipts.find({"receive_date": prefix_match(period), "status": "posted",
                                            "deleted_at": None}):
        subtotal_sen = read_cents(gr, "subtotal")
        tax_total_sen = read_cents(gr, "tax_total")
        if subtotal_sen <= 0:
            continue
        vendor = await db.vendors.find_one({"id": gr["vendor_id"]}) if gr.get("vendor_id") else None
        npwp = rules.normalize_npwp((vendor or {}).get("npwp"))
        issues = []
        if not npwp:
            issues.append("NPWP vendor kosong/tidak valid — PPN masukan tidak dapat dikreditkan tanpa faktur ber-NPWP")
        if not gr.get("invoice_no"):
            issues.append("Nomor faktur vendor (invoice_no) belum diisi di GR")
        if tax_total_sen <= 0:
            issues.append("GR tanpa PPN")
        rows.append({"source_type": "gr", "source_id": gr["id"], "faktur_no": gr.get("invoice_no") or "",
                     "tanggal_faktur": gr.get("receive_date", ""), "npwp_penjual": npwp or "",
                     "nama_penjual": (vendor or {}).get("name") or "", "npwp_pembeli": company["npwp"],
                     "dpp": cents_to_float(subtotal_sen), "ppn": cents_to_float(tax_total_sen), "outlet_id": gr.get("outlet_id"),
                     "validation_issues": issues})
    return rows


async def preview_dataset(period: str, job_type: str) -> dict:
    """Pratinjau tanpa efek samping (tidak membuat dokumen, tidak memakai nomor — A1-08 / P0-16)."""
    jt = _job_type(job_type)
    profile = await tps.require_pkp_period(period)
    kel, missing, dig, mas = [], [], [], []
    if jt in ("keluaran", "all"):
        docs = await _keluaran_docs(period)
        kel = [_row(d) for d in docs]
        missing = await _missing_faktur(period, docs)
        dig = await build_digunggung(period)
    if jt in ("masukan", "all"):
        mas = await build_masukan_dataset(period)
    return {
        "profile": {"npwp": profile["npwp"], "nitku": profile.get("nitku"), "name": profile.get("pkp_name"),
                    "efaktur_format": profile.get("efaktur_format"), "is_pkp": True},
        "keluaran": kel, "missing_faktur": missing, "digunggung": dig, "masukan": mas,
        "total_dpp": cents_to_float(sum(legacy_to_cents(r["dpp"]) or 0 for r in kel + mas)),   # P3/F5: Σ sen
        "total_ppn": cents_to_float(sum(legacy_to_cents(r["ppn"]) or 0 for r in kel + mas)),
        "warning_count": len(missing) + sum(len(r.get("validation_issues", [])) for r in kel + dig + mas),
        "notes": ["Nomor seri faktur pajak (NSFP) diberikan Coretax DJP setelah faktur diunggah — catat kembali di sini.",
                  "Struktur XML sesuai template resmi DJP; butir yang masih perlu konsultan pajak: "
                  "docs/tax/VERIFIKASI_PAJAK_2026-12.md."],
    }


# ──────────────────────────────────────────
# 4. BERKAS
# ──────────────────────────────────────────

def _num(x) -> str:
    v = float(x or 0)
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 else f"{v:.2f}".rstrip("0").rstrip(".")


def generate_coretax_xml(docs: list[dict], seller: dict) -> str:
    """XML impor faktur keluaran Coretax (TaxInvoiceBulk) — terverifikasi: urutan & nama elemen = Sample Faktur PK
    Template v1.4 resmi DJP (`rules.CORETAX_FAKTUR_ELEMENTS`, termasuk `CustomDocMonthYear` yang dulu tidak ada dan
    `BuyerAdress` apa adanya); isi kolom mengikuti sheet Keterangan converter v1.6."""
    root = ET.Element("TaxInvoiceBulk")
    root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root.set("xsi:noNamespaceSchemaLocation", "TaxInvoice.xsd")
    ET.SubElement(root, "TIN").text = seller["npwp"]
    lst = ET.SubElement(root, "ListOfTaxInvoice")
    for doc in docs:
        b = doc.get("buyer") or {}
        ti = ET.SubElement(lst, "TaxInvoice")
        values = {
            "TaxInvoiceDate": doc.get("tanggal_faktur"), "TaxInvoiceOpt": "Normal", "TrxCode": doc.get("kode_transaksi"),
            "AddInfo": "", "CustomDoc": "", "CustomDocMonthYear": "",   # dokumen pendukung (SPPB/PPBJ) — tidak dipakai
            "RefDesc": doc.get("source_no") or doc.get("doc_no"), "FacilityStamp": "",
            "SellerIDTKU": (doc.get("seller") or {}).get("nitku") or seller.get("nitku"),
            "BuyerTin": b.get("buyer_tin"), "BuyerDocument": b.get("buyer_document"),
            "BuyerCountry": b.get("buyer_country") or rules.CORETAX_COUNTRY_INDONESIA,
            "BuyerDocumentNumber": b.get("buyer_document_number"), "BuyerName": b.get("buyer_name"),
            "BuyerAdress": b.get("buyer_address"), "BuyerEmail": b.get("buyer_email"), "BuyerIDTKU": b.get("buyer_idtku"),
        }
        for tag in rules.CORETAX_FAKTUR_ELEMENTS:
            if tag != "ListOfGoodService":
                ET.SubElement(ti, tag).text = str(values[tag] or "")
        gs_list = ET.SubElement(ti, "ListOfGoodService")
        for ln in doc.get("lines") or []:
            gs = ET.SubElement(gs_list, "GoodService")
            vals = {"Opt": ln["opt"], "Code": ln["code"], "Name": ln["name"], "Unit": ln["unit"],
                    "Price": _num(ln["price"]), "Qty": _num(ln["qty"]), "TotalDiscount": _num(ln["discount"]),
                    "TaxBase": _num(ln["tax_base"]), "OtherTaxBase": _num(ln["other_tax_base"]),
                    "VATRate": _num(ln["vat_rate_pct"]), "VAT": _num(ln["vat"]), "STLGRate": "0", "STLG": "0"}
            for tag in rules.CORETAX_GOOD_SERVICE_ELEMENTS:
                ET.SubElement(gs, tag).text = vals[tag]
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")


def generate_digunggung_xml(rows: list[dict], seller: dict, period: str) -> str:
    """XML SPT Masa PPN Lampiran I.A.5 — penyerahan dengan faktur digunggung (pedagang eceran, PER-11/PJ/2025 Pasal
    51-53 & 123). Terverifikasi terhadap template resmi DJP `RetailInvoiceBulk` (contoh XML + Excel v1.2): TrxCode
    "Normal"; pembeli tanpa identitas → BuyerIdOpt NIK + 0000000000000000 dan BuyerName = keterangan penjualan (seperti
    contoh DJP "PENJUALAN HARI PERTAMA"); SerialNo teks bebas (= rujukan penjualan harian); DPP lain & PPN dibulatkan per
    baris (ROUND(.., 0)) — sama dengan `compute_ppn_document` per penjualan harian."""
    root = ET.Element("RetailInvoiceBulk")
    root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root.set("xsi:noNamespaceSchemaLocation", "schema.xsd")
    ET.SubElement(root, "TIN").text = seller["npwp"]
    ET.SubElement(root, "TaxPeriodMonth").text = str(int(period[5:7]))
    ET.SubElement(root, "TaxPeriodYear").text = period[:4]
    lst = ET.SubElement(root, "ListOfRetailInvoice")
    for r in rows:
        ri = ET.SubElement(lst, "RetailInvoice")
        vals = {"TrxCode": rules.RETAIL_TRX_CODE_NORMAL,
                "BuyerName": f"PENJUALAN ECERAN {r['tanggal']}" + (f" {r['outlet_name']}" if r.get("outlet_name") else ""),
                "BuyerIdOpt": "NIK", "BuyerIdNumber": rules.EMPTY_TIN,
                "GoodServiceOpt": r.get("goods_service_opt") or rules.CORETAX_OPT["barang"],
                "SerialNo": r.get("serial_no") or r["source_id"], "TransactionDate": r["tanggal"],
                "TaxBaseSellingPrice": _num(r["harga_jual"]), "OtherTaxBaseSellingPrice": _num(r["dpp_nilai_lain"]),
                "VAT": _num(r["ppn_aturan"]), "STLG": "0", "Info": ""}
        for tag in rules.CORETAX_RETAIL_ELEMENTS:
            ET.SubElement(ri, tag).text = vals[tag]
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode")


def _fmt_date_djp(iso_date: str) -> str:
    try:
        return datetime.strptime(str(iso_date)[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return str(iso_date)


def generate_legacy_csv(docs: list[dict]) -> str:
    """CSV e-Faktur Desktop lama (FK/FD, pipa) — format lama sistem ini dipertahankan di balik Profil Pajak untuk transisi;
    BELUM diverifikasi terhadap spesifikasi DJP. Perbaikan A1-22: tarif per baris dari dokumen, DPP kode 04 = DPP nilai
    lain, nilai dibulatkan rupiah (bukan dipotong). Nomor faktur = NSFP dari DJP bila sudah dicatat."""
    buf = io.StringIO()
    for doc in docs:
        b = doc.get("buyer") or {}
        nl = doc.get("kode_transaksi") == "04"
        dpp = rules.round_rupiah(doc.get("dpp_nilai_lain") if nl else doc.get("dpp"))
        d = str(doc.get("tanggal_faktur") or "")
        buf.write("|".join(["FK", "0", "0", str(doc.get("kode_transaksi") or ""), str(doc.get("nsfp") or ""),
                            str(int(d[5:7] or 0)), d[:4], _fmt_date_djp(d), str(b.get("buyer_tin") or ""),
                            str(b.get("buyer_name") or ""), str(b.get("buyer_address") or ""), str(dpp),
                            str(rules.round_rupiah(doc.get("ppn"))), "0", str(doc.get("doc_no") or "")]) + "\n")
        for ln in doc.get("lines") or []:
            base = ln["other_tax_base"] if nl else ln["tax_base"]
            buf.write("|".join(["FD", str(ln["no"]), "", str(ln["name"]), _num(ln["price"]), _num(ln["qty"]),
                                # money-ok: kalkulator pajak, golden F5 (harga satuan × qty baris CSV DJP)
                                _num(float(ln["price"]) * float(ln["qty"])), _num(ln["discount"]),
                                str(rules.round_rupiah(base)), str(rules.round_rupiah(ln["vat"])), "0",
                                _num(ln["vat_rate_pct"])]) + "\n")
    return buf.getvalue()


def generate_digunggung_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    buf.write("tanggal,outlet_id,harga_jual,dpp_nilai_lain,ppn_aturan,ppn_tercatat,catatan\n")
    for r in rows:
        buf.write(",".join([r["tanggal"], str(r.get("outlet_id") or ""), _num(r["harga_jual"]),
                            _num(r["dpp_nilai_lain"]), _num(r["ppn_aturan"]), _num(r["ppn_tercatat"]),
                            '"' + "; ".join(r["validation_issues"]).replace('"', "'") + '"']) + "\n")
    return buf.getvalue()


def generate_masukan_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    buf.write("tanggal,nomor_faktur_vendor,npwp_penjual,nama_penjual,dpp,ppn,catatan\n")
    for r in rows:
        buf.write(",".join([str(r["tanggal_faktur"]), str(r["faktur_no"]), r["npwp_penjual"],
                            '"' + str(r["nama_penjual"]).replace('"', "'") + '"', _num(r["dpp"]), _num(r["ppn"]),
                            '"' + "; ".join(r["validation_issues"]).replace('"', "'") + '"']) + "\n")
    return buf.getvalue()


# ──────────────────────────────────────────
# 5. JOB EKSPOR
# ──────────────────────────────────────────

async def _backfill_missing(period: str, docs: list[dict], user_id: str) -> tuple[list[dict], list[dict]]:
    """Ekspor: invoice ber-PPN terbit tanpa dokumen faktur (sebelum Profil Pajak diatur) dibuatkan dokumennya bila
    identitas pembeli lengkap; sisanya dilaporkan (E-19)."""
    from services._ar.invoice import buyer_identity, get_invoice
    created, skipped = [], []
    for m in await _missing_faktur(period, docs):
        inv = await get_invoice(m["invoice_id"])
        try:
            fk = await prepare_ar_faktur(inv, await buyer_identity(inv)) if inv else None
        except (ValidationError, ConflictError) as e:
            skipped.append({**m, "issue": e.message})
            continue
        if fk is None:
            skipped.append({**m, "issue": "Profil Pajak belum diatur pada tanggal invoice"})
            continue
        created.append(await ensure_ar_faktur(fk, user_id=user_id))
    return created, skipped


async def create_export_job(*, period: str, job_type: str, user_id: str) -> dict:
    """Buat berkas ekspor masa pajak. Tidak membuat nomor faktur pajak; dokumen yang sama dipakai ulang tiap ekspor."""
    jt = _job_type(job_type)
    profile = await tps.require_pkp_period(period)
    seller = {"npwp": profile["npwp"], "nitku": profile.get("nitku"), "name": profile.get("pkp_name")}
    fmt = profile.get("efaktur_format") or "coretax_xml"
    files: dict = {}
    kel_docs: list = []
    skipped: list = []
    dig: list = []
    mas: list = []
    if jt in ("keluaran", "all"):
        kel_docs = await _keluaran_docs(period)
        created, skipped = await _backfill_missing(period, kel_docs, user_id)
        kel_docs += created
        if kel_docs:
            if fmt == "coretax_xml":
                files["xml_keluaran"] = generate_coretax_xml(kel_docs, seller)
            else:
                files["csv_keluaran"] = generate_legacy_csv(kel_docs)
        dig = await build_digunggung(period)
        if dig:
            files["csv_digunggung"] = generate_digunggung_csv(dig)
            if fmt == "coretax_xml":
                files["xml_digunggung"] = generate_digunggung_xml(dig, seller, period)
    if jt in ("masukan", "all"):
        mas = await build_masukan_dataset(period)
        if mas:
            files["csv_masukan"] = generate_masukan_csv(mas)
    if not files:
        raise ValidationError(f"Tidak ada data faktur untuk masa {period}", code="EFAKTUR_EMPTY", field="period")
    job = make_export_job(job_type=jt, period=period, formats=sorted({k.split("_", 1)[0] for k in files}),
                          faktur_count=len(kel_docs) + len(mas),
                          total_dpp_sen=sum(read_cents(d, "dpp") for d in kel_docs)
                          + sum(legacy_to_cents(r["dpp"]) or 0 for r in mas),
                          total_ppn_sen=sum(read_cents(d, "ppn") for d in kel_docs)
                          + sum(legacy_to_cents(r["ppn"]) or 0 for r in mas),
                          files=files, created_by=user_id)
    job.update({"efaktur_format": fmt, "file_names": sorted(files), "tax_invoice_ids": [d["id"] for d in kel_docs],
                "tax_invoice_refs": [d.get("doc_no") for d in kel_docs], "skipped": skipped,
                "digunggung_count": len(dig), "seller_npwp": seller["npwp"]})
    db = get_db()
    await db.efaktur_export_jobs.insert_one({**job, **money_mark("efaktur_export_jobs")})
    if kel_docs:
        ids = [d["id"] for d in kel_docs]
        now = _now()
        await db.tax_invoices.update_many({"id": {"$in": ids}}, {"$addToSet": {"export_jobs": job["id"]},
                                                                  "$set": {"last_exported_at": now}})
        # draft → exported (atomik per filter status; faktur approved/cancelled tidak disentuh)
        await db.tax_invoices.update_many({"id": {"$in": ids}, "status": "draft"},
                                          {"$set": {"status": "exported", "exported_at": now, "updated_at": now}})
    return serialize(job)


async def list_export_jobs(period: Optional[str] = None, page: int = 1, per_page: int = 20) -> tuple[list, dict]:
    db = get_db()
    q: dict = {}
    if period:
        q["period"] = period
    skip = (page - 1) * per_page
    items = await db.efaktur_export_jobs.find(q, {"files": 0}).sort([("created_at", -1)]).skip(skip).limit(per_page) \
        .to_list(per_page)
    total = await db.efaktur_export_jobs.count_documents(q)
    return [serialize(i) for i in items], {"page": page, "per_page": per_page, "total": total}


async def get_export_job(export_id: str) -> dict:
    job = await get_db().efaktur_export_jobs.find_one({"id": export_id})
    if not job:
        raise NotFoundError("Export job")
    return serialize(job)
