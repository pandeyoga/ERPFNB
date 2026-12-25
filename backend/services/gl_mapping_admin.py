"""Pemetaan Akun (GL mapping) — layar Keuangan › Buku Besar › Pemetaan Akun (audit 30 Nov F3b).

Jurnal otomatis (penjualan, pembelian, payroll, kas & bank, pajak) memakai kunci logis (mis. `cash_on_hand`,
`output_vat`) yang dipetakan ke akun COA di `system_settings.gl_mapping` (lihat services/gl_mapping.py). Dulu hanya bisa
diubah lewat seed/pengaturan mentah; modul ini memberi katalog berlabel (kelompok, jenis akun yang diharapkan),
validasi (akun ada, bisa diposting, jenisnya cocok), simpan dengan audit, dan isi otomatis dari kode akun bawaan.
Kunci per toko (kas kecil, persediaan) disimpan sebagai {"default": coa_id, "<outlet_id>": coa_id}; layar ini
mengubah "default" dan mempertahankan override per toko.
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.exceptions import ValidationError
from services import gl_mapping
from core.audit import log as audit_log
from core.clock import now_iso as _now

# (kunci, label, kelompok, jenis akun yang diterima, wajib, per toko)
CATALOG: list[tuple[str, str, str, tuple[str, ...], bool, bool]] = [
    # Kas & Bank
    ("cash_on_hand", "Kas di tangan (setoran penjualan tunai)", "Kas & Bank", ("asset",), True, False),
    ("petty_cash", "Kas kecil toko", "Kas & Bank", ("asset",), True, True),
    ("bank_default", "Bank utama (pembayaran & penerimaan)", "Kas & Bank", ("asset",), True, False),
    ("cards_receivable", "Piutang kartu / QRIS (belum cair)", "Kas & Bank", ("asset",), True, False),
    ("marketplace_receivable", "Piutang marketplace (GoFood/Grab/Shopee)", "Kas & Bank", ("asset",), False, False),
    ("bank_charges", "Biaya administrasi & transfer bank", "Kas & Bank", ("expense",), True, False),
    ("interest_income", "Pendapatan bunga bank", "Kas & Bank", ("revenue",), False, False),
    # Penjualan & Piutang
    ("revenue_food", "Pendapatan makanan", "Penjualan & Piutang", ("revenue",), True, False),
    ("revenue_beverage", "Pendapatan minuman", "Penjualan & Piutang", ("revenue",), True, False),
    ("revenue_other", "Pendapatan lain-lain", "Penjualan & Piutang", ("revenue",), True, False),
    ("discount_expense", "Diskon penjualan", "Penjualan & Piutang", ("revenue", "expense"), True, False),
    ("sales_returns", "Retur & refund penjualan / credit note", "Penjualan & Piutang", ("revenue", "expense"), True, False),
    ("service_charge_liability", "Service charge (kewajiban ke karyawan)", "Penjualan & Piutang", ("liability",), True, False),
    ("voucher_liability", "Kewajiban voucher terjual", "Penjualan & Piutang", ("liability",), True, False),
    # P1-5 (audit 2026-12-12, L-18): DP reservasi = kewajiban, dilepas saat dipakai di tagihan/dikembalikan/hangus
    ("customer_deposit", "Uang muka pelanggan (DP reservasi)", "Penjualan & Piutang", ("liability",), True, False),
    ("voucher_breakage_income", "Pendapatan voucher kedaluwarsa", "Penjualan & Piutang", ("revenue",), False, False),
    ("ar_receivable", "Piutang usaha (AR invoice)", "Penjualan & Piutang", ("asset",), True, False),
    ("ar_revenue", "Pendapatan AR invoice", "Penjualan & Piutang", ("revenue",), True, False),
    ("platform_commission", "Komisi platform delivery", "Penjualan & Piutang", ("expense",), False, False),
    ("card_processing_fee", "Biaya MDR kartu/QRIS", "Penjualan & Piutang", ("expense",), False, False),
    ("customer_compensation", "Kompensasi pelanggan", "Penjualan & Piutang", ("expense",), False, False),
    # P0-12 (audit 2026-12-12, L-02): write-off piutang wajib berjurnal
    ("bad_debt_expense", "Beban piutang tak tertagih (write-off)", "Penjualan & Piutang", ("expense",), True, False),
    # Pembelian & Persediaan
    ("inventory", "Persediaan bahan baku", "Pembelian & Persediaan", ("asset",), True, True),
    ("inventory_in_transit", "Persediaan dalam perjalanan (transfer)", "Pembelian & Persediaan", ("asset",), True, False),
    ("voucher_inventory", "Persediaan voucher", "Pembelian & Persediaan", ("asset",), False, False),
    ("accounts_payable", "Hutang usaha (AP)", "Pembelian & Persediaan", ("liability",), True, False),
    ("goods_received_not_invoiced", "Barang diterima belum ditagih (GRNI)", "Pembelian & Persediaan", ("liability",), True, False),
    ("cogs", "Harga pokok penjualan (HPP)", "Pembelian & Persediaan", ("cogs", "expense"), True, False),
    ("inventory_variance", "Selisih stok opname", "Pembelian & Persediaan", ("cogs", "expense"), False, False),
    ("loss_breakage", "Barang rusak / waste", "Pembelian & Persediaan", ("expense", "cogs"), True, False),
    ("adjustment_income", "Pendapatan penyesuaian stok", "Pembelian & Persediaan", ("revenue",), False, False),
    # Pajak
    ("output_vat", "PPN Keluaran", "Pajak", ("liability",), True, False),
    ("input_vat", "PPN Masukan", "Pajak", ("asset",), True, False),
    ("vat_payable", "PPN kurang bayar", "Pajak", ("liability",), True, False),
    ("pb1_payable", "Pajak restoran (PB1/PBJT)", "Pajak", ("liability",), True, False),
    ("tax_penalty_expense", "Denda pajak", "Pajak", ("expense",), False, False),
    # P0-12 (L-04): PPh potong wajib punya akun utang (bank dikredit neto)
    ("withholding_pph21", "Utang PPh 21 (karyawan)", "Pajak", ("liability",), True, False),
    ("withholding_pph23", "Utang PPh 23 (jasa/royalti)", "Pajak", ("liability",), True, False),
    ("withholding_pph42", "Utang PPh 4(2) (sewa/konstruksi)", "Pajak", ("liability",), True, False),
    # SDM & Payroll
    ("salary_expense", "Beban gaji", "SDM & Payroll", ("expense",), True, False),
    ("salary_payable", "Hutang gaji", "SDM & Payroll", ("liability",), True, False),
    ("incentive_expense", "Beban insentif", "SDM & Payroll", ("expense",), False, False),
    ("travel_incentive_expense", "Beban insentif perjalanan", "SDM & Payroll", ("expense",), False, False),
    ("staff_meal_expense", "Makan karyawan", "SDM & Payroll", ("expense",), False, False),
    ("bpjs_employer_expense", "Beban BPJS perusahaan", "SDM & Payroll", ("expense",), True, False),
    ("bpjs_payable", "Hutang BPJS", "SDM & Payroll", ("liability",), True, False),
    ("employee_advance_receivable", "Piutang kasbon karyawan", "SDM & Payroll", ("asset",), True, False),
    ("lb_fund_liability", "Dana L&B (loss & breakage)", "SDM & Payroll", ("liability",), False, False),
    ("ld_fund_liability", "Dana L&D (pelatihan)", "SDM & Payroll", ("liability",), False, False),
    ("shu_payable", "Hutang SHU", "SDM & Payroll", ("liability",), False, False),
    # Aset Tetap — P0-12 (L-01): penyusutan, pelepasan & revaluasi wajib berjurnal
    ("fixed_asset", "Aset tetap (bawaan bila kategori aset tak punya akun)", "Aset Tetap", ("asset",), True, False),
    ("accumulated_depreciation", "Akumulasi penyusutan (kontra aset)", "Aset Tetap", ("asset",), True, False),
    ("depreciation_expense", "Beban penyusutan", "Aset Tetap", ("expense",), True, False),
    ("asset_disposal_gain", "Laba pelepasan aset tetap", "Aset Tetap", ("revenue",), True, False),
    ("asset_disposal_loss", "Rugi pelepasan aset tetap", "Aset Tetap", ("expense",), True, False),
    ("revaluation_surplus", "Surplus revaluasi aset tetap", "Aset Tetap", ("equity",), False, False),
    # Beban & Tutup Buku
    ("marketing_expense", "Beban marketing & promosi", "Beban & Tutup Buku", ("expense",), False, False),
    ("accrued_expenses", "Biaya yang masih harus dibayar (akrual)", "Beban & Tutup Buku", ("liability",), True, False),
    ("retained_earnings", "Laba ditahan", "Beban & Tutup Buku", ("equity",), True, False),
    ("income_summary", "Ikhtisar laba rugi (tutup buku)", "Beban & Tutup Buku", ("equity",), True, False),
]
_BY_KEY = {c[0]: c for c in CATALOG}
GROUPS = list(dict.fromkeys(c[2] for c in CATALOG))


class _Echo(dict):
    def __missing__(self, code):  # build_gl_mapping(coa_by_code) → kunci → kode akun bawaan
        return code


def default_codes() -> dict[str, tuple[str, ...]]:
    """Kode akun bawaan per kunci (dari COA standar seed) — dasar 'Isi otomatis'."""
    from seed.seed_demo import build_gl_mapping
    out: dict[str, tuple[str, ...]] = {}
    for k, v in build_gl_mapping(_Echo(), []).items():
        out[k] = ((v.get("default") if isinstance(v, dict) else v),)
    for logical, code, *_ in gl_mapping._PAYROLL_ACCOUNTS:
        out.setdefault(logical, (code,))
    out.setdefault("ar_receivable", ("1201",))
    out.setdefault("ar_revenue", ("4101", "4003", "4001"))
    out.setdefault("inventory_variance", ("5420",))
    return out


async def _raw_mapping() -> dict:
    s = await get_db().system_settings.find_one({"key": "gl_mapping"})
    return dict((s or {}).get("value") or {})


def _default_of(val) -> Optional[str]:
    return (val.get("default") if isinstance(val, dict) else val) or None


def _problem(coa: Optional[dict], types: tuple[str, ...]) -> Optional[str]:
    if not coa or coa.get("deleted_at"):
        return "Akun tidak ditemukan"
    if coa.get("is_postable") is False:
        return f"{coa.get('code')} akun header (tidak bisa diposting)"
    if coa.get("active") is False:
        return f"{coa.get('code')} nonaktif"
    if types and coa.get("type") and coa["type"] not in types:
        return f"Jenis akun {coa['type']}, seharusnya {' / '.join(types)}"
    return None


async def list_mapping() -> dict:
    from services import petty_cash_rules      # impor malas: modul itu memakai `_problem` di atas
    db = get_db()
    raw = await _raw_mapping()
    ids = set()
    for v in raw.values():
        if isinstance(v, dict):
            ids.update(x for x in v.values() if x)
        elif v:
            ids.add(v)
    coas = {c["id"]: c async for c in db.chart_of_accounts.find({"id": {"$in": list(ids)}}, {"_id": 0})}
    rows, ok, missing, invalid = [], 0, 0, 0
    missing_keys: list[str] = []
    for key, label, group, types, required, per_outlet in CATALOG:
        val = raw.get(key)
        cid = _default_of(val)
        coa = coas.get(cid) if cid else None
        problem = _problem(coa, types) if cid else None
        status = "ok" if cid and not problem else ("invalid" if cid else "missing")
        if status == "ok":
            ok += 1
        elif status == "invalid":
            invalid += 1
        elif required:
            missing += 1
            missing_keys.append(key)
        overrides = {k: v for k, v in val.items() if k != "default"} if isinstance(val, dict) else {}
        rows.append({
            "key": key, "label": label, "group": group, "types": list(types), "required": required,
            "per_outlet": per_outlet, "coa_id": cid, "coa_code": (coa or {}).get("code"),
            "coa_name": (coa or {}).get("name"), "status": status, "problem": problem,
            "outlet_overrides": len(overrides),
        })
    known = {c[0] for c in CATALOG}
    extra = sorted(k for k in raw if k not in known)
    # P0-12: pemeriksaan "pemetaan wajib lengkap" — missing_required harus 0 (transaksi yang butuh kunci kosong ditolak)
    return {"groups": GROUPS, "rows": rows, "extra_keys": extra,
            "petty_cash_categories": await petty_cash_rules.list_categories(),      # M-240: diatur di layar yang sama
            "summary": {"total": len(CATALOG), "ok": ok, "missing_required": missing, "invalid": invalid,
                        "missing_keys": missing_keys, "complete": not missing and not invalid}}


async def save_mapping(changes: dict, *, user: dict) -> dict:
    """`changes` = {kunci: coa_id | None}. None/"" mengosongkan kunci (hanya yang tidak wajib)."""
    if not isinstance(changes, dict) or not changes:
        raise ValidationError("Tidak ada perubahan", field="mapping")
    db = get_db()
    raw = await _raw_mapping()
    before = dict(raw)
    errors = []
    for key, cid in changes.items():
        cfg = _BY_KEY.get(key)
        if not cfg:
            errors.append(f"{key}: kunci tidak dikenal")
            continue
        _, label, _, types, required, per_outlet = cfg
        if not cid:
            if required:
                errors.append(f"{label}: wajib diisi")
                continue
            if per_outlet and isinstance(raw.get(key), dict):
                raw[key] = {k: v for k, v in raw[key].items() if k != "default"} or None
            else:
                raw[key] = None
            if raw.get(key) is None:
                raw.pop(key, None)
            continue
        coa = await db.chart_of_accounts.find_one({"id": cid})
        problem = _problem(coa, types)
        if problem:
            errors.append(f"{label}: {problem}")
            continue
        if per_outlet:
            cur = raw.get(key)
            raw[key] = {**(cur if isinstance(cur, dict) else {}), "default": cid}
        else:
            raw[key] = cid
    if errors:
        raise ValidationError("; ".join(errors[:6]), field="mapping")
    await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": raw, "updated_at": _now(),
                                                                          "updated_by": user["id"]}}, upsert=True)
    gl_mapping.invalidate_cache()
    changed = sorted(k for k in changes if before.get(k) != raw.get(k))
    await audit_log(user_id=user["id"], entity_type="gl_mapping", entity_id="gl_mapping", action="update",
                    before={k: before.get(k) for k in changed}, after={k: raw.get(k) for k in changed})
    return await list_mapping()


async def autofill(*, user: dict, apply: bool = True) -> dict:
    """Isi kunci yang kosong/bermasalah dari kode akun bawaan bila akun itu ada & cocok. Tidak menimpa yang sudah benar."""
    db = get_db()
    state = await list_mapping()
    codes = default_codes()
    proposal: dict[str, str] = {}
    for row in state["rows"]:
        if row["status"] == "ok":
            continue
        for code in codes.get(row["key"], ()):
            coa = await db.chart_of_accounts.find_one({"code": code, "deleted_at": None})
            if coa and not _problem(coa, tuple(row["types"])):
                proposal[row["key"]] = coa["id"]
                break
    if apply and proposal:
        state = await save_mapping(proposal, user=user)
    return {"filled": sorted(proposal), **state}
