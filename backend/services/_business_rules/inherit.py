"""Aturan yang berlaku untuk satu toko, digabung PER ISIAN: bawaan → Group → brand → toko (yang lebih khusus menang).

Aturan toko/brand hanya menyimpan yang memang berbeda; isian yang tidak ada mengikuti aturan di atasnya, jadi mengganti satu batas
toko tidak ikut melonggarkan batas lain. `null` = "tanpa batas" hanya di isian `unlimited`; di isian lain dianggap belum diisi.
Semua pemakai (batas kontrol, kas kecil, service charge, ambang anomali) dan layar Business Rules memakai `merge` yang sama."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from core.clock import today_str
from core.db import get_db, serialize
from core.exceptions import ValidationError
from services._business_rules.changes import flat
from services._business_rules.overlaps import covers
from services.control_limits import DEFAULT_LIMITS, UNLIMITED

ANOMALY_DEFAULTS: dict[str, dict] = {
    "sales_deviation": {"enabled": True, "sigma_mild": 1.5, "sigma_severe": 2.5, "window_days": 14, "min_points": 7},
    "vendor_price_spike": {"enabled": True, "pct_mild": 15, "pct_severe": 30, "window_days": 90},
    "vendor_leadtime": {"enabled": True, "days_mild": 3, "days_severe": 7, "window_days": 90},
    "ap_cash_spike": {"enabled": True, "pct_mild": 15, "pct_severe": 30},
}


@dataclass(frozen=True)
class Kind:
    defaults: dict[str, Any]                         # semua isian yang dikenal (kunci datar "a.b") dan nilai bawaannya
    unlimited: frozenset = frozenset()               # boleh `null` = tanpa batas
    higher_is_looser: frozenset = frozenset()        # angka lebih besar / tanpa batas = lebih longgar
    off_is_looser: frozenset = frozenset()           # dimatikan = lebih longgar
    defaults_apply: bool = True                      # False = tanpa satu pun aturan, tidak ada yang diperiksa


_PETTY = frozenset({"approval_threshold", "max_per_txn", "monthly_limit"})
_ANOMALY = flat(ANOMALY_DEFAULTS)
KINDS: dict[str, Kind] = {
    "control_limits_policy": Kind(DEFAULT_LIMITS, UNLIMITED, higher_is_looser=frozenset(DEFAULT_LIMITS)),
    "petty_cash_policy": Kind({**dict.fromkeys(sorted(_PETTY)), "require_receipt": True}, _PETTY, higher_is_looser=_PETTY,
                              off_is_looser=frozenset({"require_receipt"}), defaults_apply=False),
    "service_charge_policy": Kind({"lb_pct": 0.05, "ld_pct": 0}),
    "anomaly_threshold_policy": Kind(
        _ANOMALY, higher_is_looser=frozenset(k for k in _ANOMALY if k.endswith(("_mild", "_severe"))),
        off_is_looser=frozenset(k for k in _ANOMALY if k.endswith(".enabled"))),
}


@dataclass
class Effective:
    values: dict[str, Any]                           # kunci datar → nilai
    sources: dict[str, Optional[dict]]               # kunci datar → aturan asalnya; None = bawaan
    rule: Optional[dict] = None                      # aturan paling khusus yang berlaku; None = belum ada aturan
    above: Optional["Effective"] = field(default=None, repr=False)       # tanpa aturan paling khusus itu

    def nested(self) -> dict:
        """{"a.b": 1} → {"a": {"b": 1}} (bentuk `rule_data` ambang anomali)."""
        out: dict = {}
        for key, val in self.values.items():
            section, _, name = key.rpartition(".")
            (out.setdefault(section, {}) if section else out)[name] = val
        return out


def merge(rule_type: str, chain: list[dict]) -> Effective:
    """`chain` = aturan yang berlaku, dari yang paling umum."""
    kind = KINDS[rule_type]
    out = Effective(dict(kind.defaults), dict.fromkeys(kind.defaults))
    for rule in chain:
        values, sources = dict(out.values), dict(out.sources)
        for key, val in flat(rule.get("rule_data")).items():
            if key in values and (val is not None or key in kind.unlimited):
                values[key], sources[key] = val, rule
        out = Effective(values, sources, rule, above=out)
    return out


def _looser_if(kind: Kind, key: str, above: Effective) -> Optional[str]:
    """Kapan isian ini lebih longgar daripada aturan di atasnya: "higher" (lebih besar / tanpa batas), "off" (dimatikan), atau None
    (tidak ada ukurannya, atau memang belum ada yang diperiksa)."""
    if above.rule is None and not kind.defaults_apply:
        return None
    return "off" if key in kind.off_is_looser else "higher" if key in kind.higher_is_looser else None


def looser_than_above(rule_type: str, eff: Effective) -> list[str]:
    """Isian yang aturan paling khususnya sendiri membuat lebih longgar daripada aturan di atasnya."""
    if not eff.rule:
        return []

    def looser(key: str) -> bool:
        now, was = eff.values[key], eff.above.values[key]
        if eff.sources[key] is not eff.rule or now == was:
            return False
        how = _looser_if(KINDS[rule_type], key, eff.above)
        return (how == "off" and not now) or (how == "higher" and was is not None and (now is None or now > was))
    return [key for key in eff.values if looser(key)]


async def _active_rules(rule_type: str) -> list[dict]:
    """Semua aturan aktif jenis ini, versi tertinggi dulu (yang menang bila data lama masih bentrok)."""
    return [serialize(r) async for r in get_db().business_rules.find(
        {"rule_type": rule_type, "active": True, "deleted_at": None}, {"change_log": 0}).sort([("version", -1)])]


def _in_force(rules: list[dict], scope_type: str, scope_id: Optional[str], on_date: str) -> Optional[dict]:
    return next((r for r in rules if r.get("scope_type") == scope_type and r.get("scope_id") == scope_id and covers(r, on_date)), None)


def _chain(rules: list[dict], *, outlet_id: Optional[str], brand_id: Optional[str], on_date: str) -> list[dict]:
    scopes = (("group", "*"), ("brand", brand_id), ("outlet", outlet_id))
    return [r for r in (_in_force(rules, t, i, on_date) for t, i in scopes if i) if r]


async def resolve(rule_type: str, *, outlet_id: Optional[str] = None, brand_id: Optional[str] = None,
                  on_date: Optional[str] = None) -> Effective:
    """Aturan yang berlaku untuk toko ini (brand diambil dari tokonya bila tidak diberikan). Tanpa toko = tingkat brand/Group."""
    if outlet_id and not brand_id:
        brand_id = (await get_db().outlets.find_one({"id": outlet_id}, {"_id": 0, "brand_id": 1}) or {}).get("brand_id")
    return merge(rule_type, _chain(await _active_rules(rule_type), outlet_id=outlet_id, brand_id=brand_id,
                                   on_date=on_date or today_str()))


async def overview(rule_type: str, scope_type: str, scope_id: str, on_date: Optional[str] = None) -> dict:
    """Bahan layar: tiap isian + nilai yang berlaku + asalnya + nilai tanpa aturan lingkup ini, dan aturan di bawahnya yang lebih
    longgar (`looser_below`). Aturan lama tidak diubah; layar hanya menunjukkannya. `applies` False = belum ada aturan, jadi belum
    ada yang diperiksa."""
    if rule_type not in KINDS:
        raise ValidationError("Jenis aturan ini tidak punya nilai yang berlaku per lingkup", field="rule_type")
    db, day = get_db(), on_date or today_str()
    live = {"deleted_at": None}
    outlets = {o["id"]: o async for o in db.outlets.find(live, {"_id": 0, "id": 1, "name": 1, "brand_id": 1})}
    brands = {b["id"]: b async for b in db.brands.find(live, {"_id": 0, "id": 1, "name": 1})}
    rules = await _active_rules(rule_type)

    def name_of(level: str, id_: Optional[str]) -> str:
        return "Group" if level == "group" else ((outlets if level == "outlet" else brands).get(id_) or {}).get("name") or ""

    def source(rule: Optional[dict]) -> Optional[dict]:
        return rule and {"rule_id": rule["id"], "rule_name": rule.get("name"), "scope_type": rule["scope_type"],
                         "scope_name": name_of(rule["scope_type"], rule.get("scope_id"))}

    def at(level: str, id_: str) -> Effective:
        """Rantai yang selalu berakhir di lingkup ini: tanpa aturan sendiri pun `above` = aturan di atasnya."""
        brand = id_ if level == "brand" else (outlets.get(id_) or {}).get("brand_id") if level == "outlet" else None
        chain = _chain(rules, outlet_id=id_ if level == "outlet" else None, brand_id=brand, on_date=day)
        eff = merge(rule_type, chain)
        own = bool(chain) and chain[-1].get("scope_type") == level
        return eff if own else Effective(eff.values, eff.sources, None, above=eff)

    here = at(scope_type, scope_id)
    kind, compared = KINDS[rule_type], scope_type != "group"
    loose = set(looser_than_above(rule_type, here)) if compared else set()
    fields = [{"field": k, "value": v, "source": source(here.sources[k]), "above": here.above.values[k],
               "above_source": source(here.above.sources[k]), "looser": k in loose, "unlimited_ok": k in kind.unlimited,
               "looser_if": _looser_if(kind, k, here.above) if compared else None}
              for k, v in here.values.items()]
    below = []
    under = [("brand", i) for i in brands if scope_type == "group"] + [
        ("outlet", i) for i, o in outlets.items() if scope_type == "group" or (scope_type == "brand" and o.get("brand_id") == scope_id)]
    for level, id_ in sorted(under, key=lambda x: (x[0], name_of(*x))):
        eff = at(level, id_)
        keys = looser_than_above(rule_type, eff)
        if keys:
            below.append({"scope_type": level, "scope_id": id_, "scope_name": name_of(level, id_),
                          "fields": [{"field": k, "value": eff.values[k], "above": eff.above.values[k],
                                      "above_source": source(eff.above.sources[k])} for k in keys]})
    return {"scope_type": scope_type, "scope_id": scope_id, "scope_name": name_of(scope_type, scope_id),
            "own_rule": here.rule, "fields": fields, "looser_below": below,
            "applies": kind.defaults_apply or here.rule is not None or here.above.rule is not None}
