"""Profil Pajak entitas (P1-1; audit data 2026-12-12 L-13 / L-14) — PKP atau non-PKP, dapat diatur & berlaku-tanggal.

Entitas hukum di ERP = dokumen `groups` (legal_name, npwp; satu grup per instalasi — brand/outlet tidak punya identitas
hukum sendiri). Profil disimpan sebagai daftar versi berlaku-tanggal di `groups.tax_profiles`:

    {effective_from: "YYYY-MM-DD", is_pkp: bool, npwp, nitku, pkp_name, pkp_address,
     ppn_rate (pecahan, opsional → tabel tarif per tanggal), dpp_method (opsional → bawaan per tanggal),
     efaktur_format ("coretax_xml" | "efaktur_csv_legacy"), kop_map {"pph23:jasa": "24-xxx-xx"}, note}

Versi yang berlaku pada tanggal D = versi dengan effective_from ≤ D yang paling akhir. Tidak ada profil = "belum diatur":
e-Faktur ditolak 409 TAX_PROFILE_MISSING; non-PKP → e-Faktur ditolak 409 ENTITY_NOT_PKP dan invoice tidak boleh memungut
PPN. Identitas (NPWP/nama/alamat) bawaan dari `groups` lalu setelan lama COMPANY_NPWP/COMPANY_PKP_NAME/ADDRESS.
Angka & format pajak dibaca dari `services/tax_rules_id.py` (bersumber; status verifikasi per butir di
`docs/tax/VERIFIKASI_PAJAK_2026-12.md` — butir yang belum pasti tetap perlu konsultan pajak).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from core.db import get_db
from core.exceptions import ConflictError, ValidationError, require_fields
from services import tax_rules_id as rules

_FIELDS = ("effective_from", "is_pkp", "npwp", "nitku", "pkp_name", "pkp_address", "ppn_rate", "dpp_method",
           "efaktur_format", "kop_map", "note")


async def _group() -> Optional[dict]:
    db = get_db()
    return await db.groups.find_one({"deleted_at": None}, sort=[("created_at", 1)])


async def _legacy_identity() -> dict:
    from services.system_settings_service import get_value
    return {"npwp": await get_value("COMPANY_NPWP"), "name": await get_value("COMPANY_PKP_NAME"),
            "address": await get_value("COMPANY_PKP_ADDRESS")}


def iso_date(v, field: str) -> str:
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except (TypeError, ValueError):
        raise ValidationError(f"{field} harus tanggal YYYY-MM-DD", field=field)


def _bool(v, field: str) -> bool:
    if isinstance(v, bool):
        return v
    if str(v).strip().lower() in ("true", "1", "ya", "yes"):
        return True
    if str(v).strip().lower() in ("false", "0", "tidak", "no"):
        return False
    raise ValidationError(f"{field} harus true/false", field=field)


async def get_profiles() -> dict:
    """Semua versi profil + identitas bawaan entitas (untuk layar Profil Pajak)."""
    g = await _group()
    legacy = await _legacy_identity()
    versions = sorted((g or {}).get("tax_profiles") or [], key=lambda v: v.get("effective_from") or "")
    from core.clock import today_str
    current = await resolve(today_str())
    return {"group_id": (g or {}).get("id"), "legal_name": (g or {}).get("legal_name") or (g or {}).get("name"),
            "group_npwp": (g or {}).get("npwp") or legacy["npwp"], "versions": versions, "current": current,
            "dpp_methods": {k: v["label"] for k, v in rules.DPP_METHODS.items()},
            "efaktur_formats": rules.EFAKTUR_FORMATS, "kop_defaults": rules.KOP_DEFAULTS}


async def save_version(payload: dict, *, user: dict) -> dict:
    """Tambah/ganti satu versi profil (kunci: effective_from). Validasi identitas sesuai status PKP."""
    require_fields(payload, "effective_from", "is_pkp")
    g = await _group()
    if not g:
        raise ValidationError("Data Group (entitas hukum) belum ada — isi Master Group dulu", field="group")
    v: dict = {"effective_from": iso_date(payload["effective_from"], "effective_from"),
               "is_pkp": _bool(payload["is_pkp"], "is_pkp")}
    legacy = await _legacy_identity()
    raw_npwp = payload.get("npwp") or g.get("npwp") or legacy["npwp"]
    npwp = rules.normalize_npwp(raw_npwp)
    if payload.get("npwp") and not npwp:
        raise ValidationError("NPWP harus 15/16 digit (format 16 digit sejak PMK 112/2022)", field="npwp")
    if v["is_pkp"] and not npwp:
        raise ValidationError("Entitas PKP wajib punya NPWP 16 digit", field="npwp")
    v["npwp"] = npwp
    nitku = rules.nitku_for(npwp, payload.get("nitku"))
    if payload.get("nitku") and not nitku:
        raise ValidationError("NITKU harus 22 digit dan diawali NPWP entitas", field="nitku")
    v["nitku"] = nitku
    for f in ("pkp_name", "pkp_address", "note"):
        if payload.get(f) not in (None, ""):
            v[f] = str(payload[f]).strip()
    if payload.get("ppn_rate") not in (None, ""):
        try:
            r = float(payload["ppn_rate"])
        except (TypeError, ValueError):
            raise ValidationError("ppn_rate harus pecahan, contoh 0.12", field="ppn_rate")
        if not 0 < r < 1:
            raise ValidationError("ppn_rate harus pecahan 0–1 (contoh 0.12 untuk 12%)", field="ppn_rate")
        v["ppn_rate"] = r
    if payload.get("dpp_method") not in (None, ""):
        if payload["dpp_method"] not in rules.DPP_METHODS:
            raise ValidationError(f"dpp_method: {', '.join(rules.DPP_METHODS)}", field="dpp_method")
        v["dpp_method"] = payload["dpp_method"]
    fmt = payload.get("efaktur_format") or "coretax_xml"
    if fmt not in rules.EFAKTUR_FORMATS:
        raise ValidationError(f"efaktur_format: {', '.join(rules.EFAKTUR_FORMATS)}", field="efaktur_format")
    v["efaktur_format"] = fmt
    kop = payload.get("kop_map") or {}
    if not isinstance(kop, dict):
        raise ValidationError("kop_map harus objek {\"pph23:jasa\": \"24-xxx-xx\"}", field="kop_map")
    clean_kop = {}
    for k, val in kop.items():
        wh_type = str(k).split(":", 1)[0]
        if wh_type not in rules.BUPOT_TYPES or ":" not in str(k):
            raise ValidationError(f"kop_map: kunci {k!r} harus '<pph23|pph42>:<jenis>'", field="kop_map")
        if val in (None, ""):
            continue
        if not rules.KOP_PATTERN.match(str(val).strip()):
            raise ValidationError(f"kop_map[{k}]: format kode objek pajak NN-NNN-NN", field="kop_map")
        clean_kop[str(k)] = str(val).strip()
    if clean_kop:
        v["kop_map"] = clean_kop
    try:
        rules.ppn_terms(v["effective_from"], rate=v.get("ppn_rate"), dpp_method=v.get("dpp_method"))
    except ValueError as e:
        raise ValidationError(str(e), field="ppn_rate")
    now = datetime.now(timezone.utc).isoformat()
    v.update({"set_by": user.get("id"), "set_at": now})
    before = [x for x in (g.get("tax_profiles") or []) if x.get("effective_from") == v["effective_from"]]
    db = get_db()
    await db.groups.update_one({"id": g["id"]}, {"$pull": {"tax_profiles": {"effective_from": v["effective_from"]}}})
    await db.groups.update_one({"id": g["id"]}, {"$push": {"tax_profiles": {"$each": [v], "$sort": {"effective_from": 1}}},
                                                 "$set": {"updated_at": now}})
    from core.audit import log as audit_log
    await audit_log(user_id=user.get("id"), entity_type="tax_profile", entity_id=g["id"], action="save_version",
                    before=before[0] if before else None, after=v)
    return v


async def resolve(on_date: str) -> Optional[dict]:
    """Profil yang berlaku pada tanggal (YYYY-MM-DD) + identitas lengkap; None bila belum pernah diatur."""
    g = await _group()
    versions = sorted((g or {}).get("tax_profiles") or [], key=lambda v: v.get("effective_from") or "")
    d = str(on_date)[:10]
    hit = None
    for v in versions:
        if (v.get("effective_from") or "") <= d:
            hit = v
    if not hit:
        return None
    legacy = await _legacy_identity()
    npwp = rules.normalize_npwp(hit.get("npwp") or g.get("npwp") or legacy["npwp"])
    return {**hit, "configured": True, "scope": "group", "group_id": g.get("id"), "npwp": npwp,
            "nitku": rules.nitku_for(npwp, hit.get("nitku")),
            "pkp_name": hit.get("pkp_name") or g.get("legal_name") or legacy["name"] or g.get("name"),
            "pkp_address": hit.get("pkp_address") or g.get("address") or legacy["address"] or "",
            "efaktur_format": hit.get("efaktur_format") or "coretax_xml", "kop_map": hit.get("kop_map") or {}}


async def input_vat_creditable(on_date: str) -> bool:
    """PPN masukan pembelian bisa dikreditkan pada tanggal itu? Entitas non-PKP → False: PPN masukan menjadi bagian biaya
    perolehan persediaan (PSAK 202/IAS 2 ¶11; L-48 / A2-19 — perlu verifikasi konsultan pajak). PKP atau profil belum
    diatur → True (perilaku lama: PPN masukan dibukukan sebagai aset `input_vat`)."""
    p = await resolve(on_date)
    return not (p is not None and not p.get("is_pkp"))


def terms(on_date: str, profile: Optional[dict]) -> dict:
    """Ketentuan PPN (tarif, metode DPP, kode transaksi) pada tanggal; profil boleh None (tabel bawaan)."""
    try:
        return rules.ppn_terms(on_date, rate=(profile or {}).get("ppn_rate"),
                               dpp_method=(profile or {}).get("dpp_method"))
    except ValueError as e:
        raise ValidationError(str(e), field="invoice_date")


async def require_pkp(on_date: str) -> dict:
    """Profil PKP yang berlaku — selain itu 409 yang jelas (tanpa e-Faktur, tanpa PPN keluaran)."""
    p = await resolve(on_date)
    if not p:
        raise ConflictError("Profil Pajak entitas belum diatur (PKP/non-PKP) — atur di Tax & Compliance › PPN",
                            code="TAX_PROFILE_MISSING", field="tax_profile")
    if not p.get("is_pkp"):
        raise ConflictError("Entitas bukan PKP — tidak menerbitkan Faktur Pajak/e-Faktur dan tidak memungut PPN",
                            code="ENTITY_NOT_PKP", field="tax_profile")
    if not p.get("npwp"):
        raise ConflictError("NPWP entitas PKP belum diisi di Profil Pajak", code="TAX_PROFILE_MISSING", field="npwp")
    return p


def period_bounds(period: str) -> tuple[str, str]:
    import calendar
    try:
        y, m = int(str(period)[:4]), int(str(period)[5:7])
        last = calendar.monthrange(y, m)[1]
    except (TypeError, ValueError, calendar.IllegalMonthError):
        raise ValidationError("period harus YYYY-MM", field="period")
    return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{last:02d}"


async def require_pkp_period(period: str) -> dict:
    """Gerbang e-Faktur per masa pajak: entitas harus PKP pada (sebagian) masa itu — 409 bila belum diatur/non-PKP.
    Mengembalikan profil PKP yang berlaku paling akhir di masa tsb (identitas penjual pada berkas ekspor)."""
    first, last = period_bounds(period)
    g = await _group()
    versions = sorted((g or {}).get("tax_profiles") or [], key=lambda v: v.get("effective_from") or "")
    in_period = [v["effective_from"] for v in versions if first < (v.get("effective_from") or "") <= last]
    pkp = None
    for d in [last, *reversed(in_period), first]:
        p = await resolve(d)
        if p and p.get("is_pkp"):
            pkp = p
            break
    if pkp is None:
        await require_pkp(last)   # → 409 TAX_PROFILE_MISSING / ENTITY_NOT_PKP dengan pesan yang jelas
        raise ConflictError("Entitas bukan PKP pada masa pajak ini", code="ENTITY_NOT_PKP", field="period")
    if not pkp.get("npwp"):
        raise ConflictError("NPWP entitas PKP belum diisi di Profil Pajak", code="TAX_PROFILE_MISSING", field="npwp")
    return pkp


async def withholder_identity(on_date: str) -> dict:
    """Identitas pemotong PPh (e-Bupot) — berlaku untuk PKP maupun non-PKP; NPWP wajib."""
    p = await resolve(on_date)
    g = await _group() or {}
    legacy = await _legacy_identity()
    npwp = (p or {}).get("npwp") or rules.normalize_npwp(g.get("npwp") or legacy["npwp"])
    if not npwp:
        raise ConflictError("NPWP pemotong belum diisi (Profil Pajak / Master Group)", code="TAX_IDENTITY_MISSING",
                            field="npwp")
    return {"npwp": npwp, "nitku": (p or {}).get("nitku") or rules.nitku_for(npwp),
            "name": (p or {}).get("pkp_name") or g.get("legal_name") or legacy["name"] or g.get("name") or "",
            "kop_map": (p or {}).get("kop_map") or {}}
