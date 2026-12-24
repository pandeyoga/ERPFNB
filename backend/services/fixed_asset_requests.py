"""Jurnal perolehan aset tetap yang DIAJUKAN dan menunggu diposting orang lain.

"Tambah Aset → dibayar dari kas/bank" (dan hutang/saldo awal) dulu langsung membukukan Dr aset / Cr rekening oleh satu
orang, padahal jurnal manual, voucher, dan pembayaran sudah wajib dua orang. Kini, tanpa izin eksplisit
`finance.sod.override`, jurnalnya masuk pengajuan (`_finance/journal_requests.py`, `link` = asetnya):
- asetnya langsung tercatat, bertanda `acquisition_request_id`, belum bernilai di buku besar;
- orang lain memposting → jurnal perolehan yang sama persis dengan posting langsung (sumber `fixed_asset_acquisition:<id>`,
  jadi arus kas & laporan membacanya sama) dan `acquisition_je_id` terisi;
- proses berhenti di tengah posting → posting ulang memakai jurnal yang sudah ada, bukan jurnal kedua;
- ditolak/ditarik → tandanya dilepas; perolehannya bisa dicatat ulang dari detail aset.
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.exceptions import ConflictError
from core.money import cents_to_float, read_cents
from services._finance.journal_requests import ASSET_LINK

_GONE = "Aset untuk pengajuan ini sudah dihapus, sudah berjurnal, atau diajukan ulang — tolak pengajuan ini"


async def submit(asset: dict, asset_acc: str, credit_acc: str, entry_date: str, *, user: dict, request_id: str) -> dict:
    """Ajukan jurnal perolehan `asset` (tanpa pemberitahuan — `notify` dipanggil sesudah asetnya tersimpan)."""
    from services._finance.journal_requests import submit_request
    cost, memo = cents_to_float(read_cents(asset, "purchase_cost")), f"Perolehan {asset['asset_code']}"
    return await submit_request({
        "entry_date": entry_date, "description": f"Perolehan aset {asset['name']} [{asset['asset_code']}]",
        "outlet_id": asset.get("outlet_id"),
        "lines": [{"coa_id": asset_acc, "dr": cost, "cr": 0, "memo": memo},
                  {"coa_id": credit_acc, "dr": 0, "cr": cost, "memo": memo}],
    }, user=user, request_id=request_id, notify=False, link={"type": ASSET_LINK, "asset_id": asset["id"]})


async def notify(asset: dict, *, user: dict) -> None:
    from services._finance.journal_requests import notify_posters
    from utils.rupiah import rp
    await notify_posters(title="Jurnal perolehan aset menunggu posting", outlet_id=asset.get("outlet_id"),
                         exclude={user["id"]}, body=f"{asset['name']} · {rp(asset.get('purchase_cost'))}",
                         source_type="fixed_asset", source_id=asset["id"])


WAITING = "Jurnal perolehan aset ini sudah diajukan dan menunggu diposting orang lain (Finance › Jurnal)"


async def open_ids(assets: list[dict]) -> set[str]:
    """Id aset yang pengajuan jurnal perolehannya masih menunggu diposting."""
    from services._finance.journal_requests import POSTING, SUBMITTED, request_states
    asked = {a["id"]: a["acquisition_request_id"] for a in assets
             if a.get("acquisition_request_id") and not a.get("acquisition_je_id")}
    states = await request_states(list(asked.values())) if asked else {}
    return {i for i, rid in asked.items() if (states.get(rid) or {}).get("status") in (SUBMITTED, POSTING)}


async def is_open(asset: dict) -> bool:
    return asset["id"] in await open_ids([asset]) if asset.get("id") else False


async def assert_booked(asset: dict, action: str) -> None:
    """Aset yang harga perolehannya belum masuk buku besar tidak boleh disusutkan/dilepas/direvaluasi: bila pengajuannya
    ditolak, buku besar berisi penyusutan atau rugi untuk aset yang tidak pernah tercatat."""
    if await is_open(asset):
        raise ConflictError(f"{WAITING}. Aset baru bisa {action} sesudah jurnal itu diposting",
                            code="ASSET_ACQUISITION_SUBMITTED")


async def _asset(link: dict, request_id: str) -> Optional[dict]:
    return await get_db().fixed_assets.find_one({"id": link["asset_id"], "deleted_at": None,
                                                 "acquisition_request_id": request_id})


# ---- dipanggil `_finance/journal_requests.py` ----

async def assert_open(link: dict, request_id: str) -> None:
    if not await _asset(link, request_id):
        raise ConflictError(_GONE, code="ASSET_ACQUISITION_EXISTS")


async def post(link: dict, request: dict, *, user: dict) -> dict:
    from services.fixed_asset_service import post_requested_acquisition
    asset = await _asset(link, request["id"])
    if not asset:
        raise ConflictError(_GONE, code="ASSET_ACQUISITION_EXISTS")
    lines = request["lines"]
    return await post_requested_acquisition(
        asset["id"], asset_acc=next(ln["coa_id"] for ln in lines if read_cents(ln, "dr")),
        credit_acc=next(ln["coa_id"] for ln in lines if read_cents(ln, "cr")), entry_date=request["entry_date"],
        user_id=user["id"])


async def match_posted(link: dict, je: dict, *, user: dict) -> Optional[str]:
    return None      # `post` sudah mengisi `acquisition_je_id`


async def release(link: dict, request_id: str) -> None:
    await get_db().fixed_assets.update_one(
        {"id": link["asset_id"], "acquisition_request_id": request_id, "acquisition_je_id": None},
        {"$set": {"acquisition_request_id": None, "acquisition_method": None, "acquisition_credit_id": None}})
