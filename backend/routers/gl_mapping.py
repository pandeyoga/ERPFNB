"""/api/finance/gl-mapping — Pemetaan Akun (kunci jurnal otomatis → akun COA). Lihat services/gl_mapping_admin.py."""
from typing import Optional

from fastapi import APIRouter, Depends

from core.exceptions import ok_envelope
from core.security import require_any_perm
from models.money_in import GlMappingAutofillIn, GlMappingSaveIn, PettyCashCategoriesIn  # G9: body bermodel
from services import gl_mapping_admin as gma
from services import petty_cash_rules

router = APIRouter(prefix="/api/finance/gl-mapping", tags=["gl-mapping"])

_READ = require_any_perm("finance.coa.manage", "finance.journal_entry.read", "admin.system_settings.manage")
_MANAGE = require_any_perm("finance.coa.manage")


@router.get("")
async def get_mapping(user: dict = Depends(_READ)):
    """Daftar kunci pemetaan per kelompok + status (ok / belum diisi / bermasalah)."""
    return ok_envelope(await gma.list_mapping())


@router.put("")
async def save_mapping(body: GlMappingSaveIn, user: dict = Depends(_MANAGE)):
    """Simpan perubahan: {"mapping": {kunci: coa_id}} — divalidasi (akun ada, bisa diposting, jenis cocok)."""
    return ok_envelope(await gma.save_mapping(body.mapping, user=user))


@router.put("/petty-cash-categories")
async def save_petty_cash_categories(body: PettyCashCategoriesIn, user: dict = Depends(_MANAGE)):
    """M-240: kategori kas kecil toko → akun beban. Baris ber-`id` diubah, tanpa `id` ditambahkan, yang tidak dikirim tetap."""
    return ok_envelope(await petty_cash_rules.save_categories([c.model_dump() for c in body.categories], user=user))


@router.post("/autofill")
async def autofill(body: Optional[GlMappingAutofillIn] = None, user: dict = Depends(_MANAGE)):
    """Isi kunci kosong/bermasalah dari kode akun COA standar. `{"apply": false}` = pratinjau."""
    return ok_envelope(await gma.autofill(user=user, apply=not (body is not None and body.apply is False)))
