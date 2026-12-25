"""_journal/inventory.py — journal postings for inventory events.

P3/F4 (ADR-0012): nominal dibaca dalam integer sen (`money.read_cents`, cadangan cermin lama) dan diposting sebagai
`dr_sen`/`cr_sen` — nilai jurnal persediaan = nilai mutasi stok (`total_cost_sen`) persis, tanpa ambang pembulatan."""
from typing import Optional

from core.clock import today_str
from core.money import read_cents
from services import gl_mapping
from services._journal._common import _post_journal


def _dir(doc: dict, gain_f: str, loss_f: str, total_f: str) -> tuple[int, int]:
    """(untung, rugi) dalam sen; dokumen lama tanpa rincian arah → dari total bertanda."""
    if gain_f in doc or loss_f in doc or f"{gain_f}_sen" in doc or f"{loss_f}_sen" in doc:
        return read_cents(doc, gain_f) or 0, read_cents(doc, loss_f) or 0
    total = read_cents(doc, total_f) or 0
    return max(total, 0), max(-total, 0)


async def post_for_adjustment(adj: dict, *, user_id: str) -> Optional[dict]:
    """Adjustment per ARAH (L-15 / E-22, A2-04 — dulu satu baris dari nilai bersih, sehingga baris −/+ saling
    menghapus dan kerugian lenyap dari GL):
       untung (`gain_value`): Dr Persediaan / Cr inventory_variance (contra-HPP, RPT-09)
       rugi   (`loss_value`): Dr loss_breakage / Cr Persediaan
    Dokumen lama tanpa gain/loss → arah dari `total_value` bertanda."""
    gain, loss = _dir(adj, "gain_value", "loss_value", "total_value")
    if gain <= 0 and loss <= 0:
        return None
    inv_acc = await gl_mapping.resolve("inventory", scope_outlet_id=adj["outlet_id"])
    lines = []
    if gain > 0:
        income_acc = await gl_mapping.resolve_or("inventory_variance", "cogs")  # RPT-09: contra-COGS
        lines += [
            {"coa_id": inv_acc, "dr_sen": gain, "cr_sen": 0, "memo": "Adj +"},
            {"coa_id": income_acc, "dr_sen": 0, "cr_sen": gain, "memo": "Adj income"},
        ]
    if loss > 0:
        loss_acc = await gl_mapping.resolve("loss_breakage")
        lines += [
            {"coa_id": loss_acc, "dr_sen": loss, "cr_sen": 0, "memo": f"Adj {adj.get('reason','')}"},
            {"coa_id": inv_acc, "dr_sen": 0, "cr_sen": loss, "memo": "Inv reduction"},
        ]
    return await _post_journal(
        entry_date=adj["adjustment_date"],
        description=f"Adjustment {adj.get('doc_no','')}: {adj.get('reason','')}",
        source_type="adjustment",
        source_id=adj["id"],
        lines=lines,
        user_id=user_id,
        dim_outlet=adj["outlet_id"],
    )


async def post_for_opname(session: dict, *, user_id: str, late_date: Optional[str] = None) -> Optional[dict]:
    """Opname variance per arah (nilai rata-rata tertimbang, L-15):
       kurang (`variance_loss_value`) → Dr COGS, Cr Inventory
       lebih  (`variance_gain_value`) → Dr Inventory, Cr COGS (contra, RPT-09)
    `late_date` = bagian yang baru terjadi sesudah `opname_date` (opname bulan lalu, `_inventory/opname_booking.place`:
    kekurangan yang melebihi stok waktu itu, dan koreksi harga): jurnal terpisah bertanggal itu.
    Dokumen lama tanpa rincian arah → dari `total_variance_value` bertanda."""
    gain, loss = _dir(session, "variance_gain_value", "variance_loss_value", "total_variance_value")
    if gain <= 0 and loss <= 0:
        return None
    inv_acc = await gl_mapping.resolve("inventory", scope_outlet_id=session["outlet_id"])
    cogs_acc = await gl_mapping.resolve("cogs")
    lines = []
    if loss > 0:
        lines += [
            {"coa_id": cogs_acc, "dr_sen": loss, "cr_sen": 0, "memo": "Opname variance (less)"},
            {"coa_id": inv_acc, "dr_sen": 0, "cr_sen": loss, "memo": "Inventory reduction"},
        ]
    if gain > 0:
        lines += [
            {"coa_id": inv_acc, "dr_sen": gain, "cr_sen": 0, "memo": "Opname variance (more)"},
            {"coa_id": cogs_acc, "dr_sen": 0, "cr_sen": gain, "memo": "Opname variance (more) — contra HPP"},
        ]
    return await _post_journal(
        entry_date=late_date or session["opname_date"],
        description=f"Opname {session.get('doc_no','')} periode {session['period']}"
                    + (f", bagian sesudah {session['opname_date']}" if late_date else ""),
        source_type="opname",
        source_id=f"{session['id']}:sesudah" if late_date else session["id"],
        lines=lines,
        user_id=user_id,
        dim_outlet=session["outlet_id"],
    )


def _received(ln: dict) -> int:
    v = read_cents(ln, "received_value", default=None)
    return v if v is not None else read_cents(ln, "total_cost") or 0


async def post_for_transfer(t: dict, *, stage: str, user_id: str) -> Optional[dict]:
    """A8/L-35: transfer antar toko lewat akun dalam perjalanan.
       send:    Dr In-Transit / Cr Persediaan(asal)                     — nilai kirim (rata-rata toko asal)
       receive: Dr Persediaan(tujuan) [diterima] + Dr loss_breakage [susut di jalan] / Cr In-Transit [nilai kirim];
                kekurangan yang menunggu disetujui (M-197) tetap di In-Transit → `post_for_transfer_shortage`
       cancel:  Dr Persediaan(asal) / Cr In-Transit                     — barang kembali ke toko asal"""
    rows = t.get("lines", [])
    total = sum(read_cents(ln, "total_cost") or 0 for ln in rows)
    if total <= 0:
        return None
    transit = await gl_mapping.resolve("inventory_in_transit")
    outlet = t["to_outlet_id"] if stage == "receive" else t["from_outlet_id"]
    inv = await gl_mapping.resolve("inventory", scope_outlet_id=outlet)
    if stage == "receive":
        recv = sum(_received(ln) for ln in rows)
        short = 0 if t.get("shortage_status") == "awaiting_approval" else total - recv
        if recv + short <= 0:
            return None
        lines = [{"coa_id": inv, "dr_sen": recv, "cr_sen": 0, "memo": "Transfer receive"}]
        if short > 0:
            lines.append({"coa_id": await gl_mapping.resolve("loss_breakage"), "dr_sen": short, "cr_sen": 0,
                          "memo": "Selisih transfer (susut di jalan)"})
        lines.append({"coa_id": transit, "dr_sen": 0, "cr_sen": recv + short, "memo": "Transfer receive"})
    else:
        dr, cr = (transit, inv) if stage == "send" else (inv, transit)
        lines = [
            {"coa_id": dr, "dr_sen": total, "cr_sen": 0, "memo": f"Transfer {stage}"},
            {"coa_id": cr, "dr_sen": 0, "cr_sen": total, "memo": f"Transfer {stage}"},
        ]
    return await _post_journal(
        entry_date=t["transfer_date"],
        description=f"Transfer {t.get('doc_no', '')} ({stage})",
        source_type="transfer",
        source_id=f"{t['id']}:{stage}",
        lines=lines,
        user_id=user_id,
        dim_outlet=outlet,
    )


async def post_for_transfer_shortage(t: dict, *, stage: str, amount_sen: int, outlet_id: str, user_id: str) -> Optional[dict]:
    """Barang kurang yang tertahan di In-Transit (M-197): `loss` = disetujui rugi → Dr loss_breakage; `found<n>` = ketemu di
    toko `outlet_id` → Dr Persediaan toko itu. Cr In-Transit; tanggal = hari keputusan."""
    if amount_sen <= 0:
        return None
    debit = await gl_mapping.resolve("loss_breakage") if stage == "loss" else await gl_mapping.resolve(
        "inventory", scope_outlet_id=outlet_id)
    memo = "Barang kurang disetujui" if stage == "loss" else "Barang kurang ketemu"
    return await _post_journal(
        entry_date=today_str(), description=f"Transfer {t.get('doc_no', '')} ({memo.lower()})", source_type="transfer",
        source_id=f"{t['id']}:{stage}", user_id=user_id, dim_outlet=outlet_id,
        lines=[{"coa_id": debit, "dr_sen": amount_sen, "cr_sen": 0, "memo": memo},
               {"coa_id": await gl_mapping.resolve("inventory_in_transit"), "dr_sen": 0, "cr_sen": amount_sen, "memo": memo}])
