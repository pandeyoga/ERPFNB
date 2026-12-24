"""UAT paket P — temuan penguji layar pembelian dan kas & bank — tanpa jaringan, data lewat produsen asli.

- Settlement bank: toko yang disebut keterangan mutasi tidak boleh dijurnal ke toko lain.
- Payment run yang dibayar satu transfer = satu kandidat rekonsiliasi; nominal yang beda harus dikonfirmasi.
- Dua rekening bank tidak boleh memakai satu akun GL; total saldo buku tidak menghitung akun yang sama dua kali.
- PPN PO dari RFQ, satuan persen pajak, dan pesan pembelian menyebut baris serta nomor dokumen.
"""
import pytest

from tests.test_p3_money_f2 import A, B, run
from tests.test_p3_money_f3 import _d, _sales, db, frozen  # noqa: F401 — fixture dipakai bersama (dunia F2/F3)
from tests.test_uat_e import _credit, _recon, _settle_world, _world


# ───────────────────────────── settlement salah toko ─────────────────────────────

async def _named_stores(db, *names: str) -> dict:
    """Toko tambahan lewat Master Data → {nama: id}."""
    from services import master_service as ms
    out = {}
    for i, name in enumerate(names):
        o = await ms.insert_record("outlets", {"code": f"S{i}", "name": name, "brand_id": "b-1", "active": True},
                                   user_id=A["id"], uniq="code")
        out[name] = o["id"]
    return out


def test_settlement_toko_bernama_umum_tidak_diusulkan_ke_toko_lain(db, frozen):
    """"The Bakery" semua katanya umum: dulu tidak dikenali, lalu penjualan The Lounge diusulkan sebagai usulan jadi."""
    async def go():
        ctx = await _settle_world(db)
        o = await _named_stores(db, "The Bakery", "The Lounge")
        await _sales(db, o["The Lounge"], _d(1), (1_000_000, 0, 0), [("DEBIT", 1_000_000)])
        salah = await _recon(ctx, (0, "SETTLEMENT EDC THE BAKERY", 993_000))
        await _sales(db, o["The Bakery"], _d(1), (1_000_000, 0, 0), [("DEBIT", 1_000_000)])
        benar = await _recon(ctx, (0, "SETTLEMENT EDC THE BAKERY 001", 993_000))
        return o, salah["rows"][0], benar["rows"][0]

    o, salah, benar = run(go())
    assert salah["status"] == "pilihan" and not salah.get("lines"), salah
    assert "tidak sesuai keterangan mutasi" in salah["explanation"]
    assert all("tidak sesuai keterangan mutasi" in x["explanation"] for x in salah["options"])
    assert benar["status"] == "usulan" and _credit(benar) == {o["The Bakery"]: 1_000_000}


@pytest.mark.parametrize("ket,toko", [
    ("SETTLEMENT EDC THE BAKERY", {"b"}), ("STLM THE BAKERY KEMANG QRIS", {"bk"}), ("QRIS THE BAKERY-KEMANG", {"bk"}),
    ("QRIS KEMANG", {"bk", "kk"}), ("QRIS LOUNGE", {"l"}), ("EDC LNG 0012", {"l"}), ("EDC MERCHANT BAKERY", None),
    ("THEBAKERY", None), ("QRIS 001", None), ("", None)])
def test_nama_toko_di_keterangan_mutasi(ket, toko):
    from services.ai_finance.settlement import _named_outlets
    outlets = {"b": {"name": "The Bakery", "code": "BK"}, "bk": {"name": "The Bakery Kemang", "code": "BKM"},
               "kk": {"name": "Kopi Kemang", "code": "KKM"}, "l": {"name": "The Lounge", "code": "LNG"}}
    assert _named_outlets(ket, outlets) == toko
    # kata yang dipakai semua toko (nama grup) tidak menunjuk toko mana pun
    assert _named_outlets("QRIS AURORA", {"1": {"name": "Aurora Satu"}, "2": {"name": "Aurora Dua"}}) is None
