"""Default rule templates and seed function used by Admin 'Seed Defaults' button.

Hanya aturan & kolom yang sungguh dibaca (M-382). Sengaja tidak dibuat: `sales_input_schema` (channel & metode bayar diatur di
Master Data) dan `incentive_policy` (insentif dihitung dari skema di HR; batas atasnya di `control_limits_policy`)."""
from __future__ import annotations

from core.db import get_db

from services._business_rules._common import _now
from services._business_rules.crud import create_rule
from services.control_limits import DEFAULT_LIMITS


DEFAULT_RULES: dict[str, dict] = {
    "petty_cash_policy": {
        "name": "Kebijakan Kas Kecil Standar",
        "description": "Batas belanja tanpa persetujuan, maksimum per transaksi & per bulan, dan kewajiban foto struk.",
        "rule_data": {
            "monthly_limit": 5_000_000,
            "max_per_txn": 500_000,
            "approval_threshold": 250_000,
            "require_receipt": True,
        },
    },
    "service_charge_policy": {
        "name": "Service Charge Standar",
        "description": "5% service charge dengan potongan L&B 1%.",
        "rule_data": {
            "service_charge_pct": 0.05,
            "lb_pct": 0.01,
            "ld_pct": 0.0,
            "default_working_days": 22,
        },
    },
    "anomaly_threshold_policy": {
        "name": "Threshold Deteksi Anomali Standar",
        "description": "Default thresholds untuk deteksi anomali real-time (sales, vendor, AP/cash).",
        "rule_data": {
            "sales_deviation": {
                "enabled": True,
                "sigma_mild": 1.5,
                "sigma_severe": 2.5,
                "window_days": 14,
                "min_points": 7,
            },
            "vendor_price_spike": {
                "enabled": True,
                "pct_mild": 15,
                "pct_severe": 30,
                "window_days": 90,
            },
            "vendor_leadtime": {
                "enabled": True,
                "days_mild": 3,
                "days_severe": 7,
                "window_days": 90,
            },
            "ap_cash_spike": {
                "enabled": True,
                "pct_mild": 15,
                "pct_severe": 30,
            },
        },
    },
    "control_limits_policy": {
        "name": "Batas Kontrol Standar",
        "description": "Batas nominal yang butuh orang kedua (opname, kiriman antar toko), batas insentif & kasbon, "
                       "dan hari peringatan uang yang belum masuk bank.",
        "rule_data": dict(DEFAULT_LIMITS),
    },
}


async def seed_defaults(*, user: dict, overwrite: bool = False) -> int:
    """Insert one default rule per supported rule_type at scope=group/* if missing.
    Returns the number of rules inserted.
    """
    db = get_db()
    inserted = 0
    for rt, tpl in DEFAULT_RULES.items():
        existing = await db.business_rules.find_one(
            {
                "deleted_at": None,
                "rule_type": rt,
                "scope_type": "group",
                "scope_id": "*",
            }
        )
        if existing and not overwrite:
            continue
        if existing and overwrite:
            await db.business_rules.update_one(
                {"id": existing["id"]},
                {"$set": {"active": False, "updated_at": _now()}},
            )
        await create_rule(
            {
                "rule_type": rt,
                "scope_type": "group",
                "scope_id": "*",
                "rule_data": tpl["rule_data"],
                "name": tpl["name"],
                "description": tpl["description"],
                "active": True,
                "effective_from": None,
                "effective_to": None,
            },
            user=user,
        )
        inserted += 1
    return inserted
