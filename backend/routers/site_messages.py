"""Pesan dari formulir kontak situs untuk staf toko/Group (M-309). Pengirimannya: `POST /api/public/contact`."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import require_perm
from models.site_message_in import SiteMessageStatusIn
from services import site_message_service as svc

router = APIRouter(prefix="/api/outlet/site-messages", tags=["site-messages"])


@router.get("")
async def list_site_messages(
    status: Optional[Literal["new", "replied", "done"]] = None,
    q: Optional[str] = Query(None, max_length=100),
    outlet_id: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm(svc.PERM)),
):
    items, meta = await svc.list_messages(user=user, status=status, q=(q or "").strip() or None, outlet_id=outlet_id,
                                          page=page, per_page=per_page)
    return ok_envelope(items, meta)


@router.get("/{message_id}")
async def get_site_message(message_id: str, user: dict = Depends(require_perm(svc.PERM))):
    return ok_envelope(await svc.get_message(message_id, user=user))


@router.post("/{message_id}/status")
async def set_site_message_status(message_id: str, body: SiteMessageStatusIn, user: dict = Depends(require_perm(svc.PERM))):
    """Tandai `replied` (sudah dibalas), `done` (selesai; alasan wajib bila belum dibalas), atau `new` (buka lagi)."""
    return ok_envelope(await svc.set_status(message_id, body.status, body.note, user=user))
