"""Pembantu tes: isi draf invoice AR yang "dilihat" pengirimnya, wajib disebut saat mengirim (M-473)."""


async def seen(db, invoice_id: str) -> dict:
    inv = await db.ar_invoices.find_one({"id": invoice_id})
    return {"version": inv.get("draft_version") or 0, "total_amount": inv["total_amount"]}
