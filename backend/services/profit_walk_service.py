"""Profit Walk (waterfall Revenue → COGS → Gross Profit → OPEX → Net Profit) & Period Compare di Performance Analytics.

Satu angka, satu fungsi (uji GKM-1): angkanya dari `_finance/reports.py::profit_loss_between` (akun, tanda, dan cakupan sama
dengan layar Laba Rugi) dan jendela pembandingnya dari `period_compare.compare_window`. Jadi MTD vs LMTD di sini = total,
kolom pembanding, dan persentase di Laba Rugi: naik/turun dihitung dari rentang hari yang sama (s.d. hari terakhir yang semua
tokonya sudah melapor), bukan dari bulan berjalan yang belum lengkap vs bulan lalu.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Optional

from core import clock
from core.exceptions import ValidationError
from core.money import cents_to_float as rp
from services._finance.reports import profit_loss_between
from services._finance.scope import LedgerScope
from services._finance.store_results import opname_note
from services.cache_service import cache_or_compute
from services.period_compare import CompareWindow, cogs_gap_note, compare_window

PERIOD_KINDS = ("mtd", "lmtd", "qtd", "ytd", "yoy", "last_month")
_SHIFT = {"lmtd": -1, "yoy": -12}                      # pembanding rentang hari yang sama dengan bulan berjalan
_NEEDS_COGS = frozenset({"cogs", "gross_profit", "net_income"})

# label tahap, angka laba rugi, arah terhadap laba, jenis batang
_STAGES = (("Revenue", "revenue", 1, "positive"), ("COGS", "cogs", -1, "negative"),
           ("Gross Profit", "gross_profit", 1, "subtotal"), ("OPEX", "expense", -1, "negative"),
           ("Net Profit", "net_income", 1, "total"))
_RUNNING = {"revenue": "revenue", "cogs": "gross_profit", "gross_profit": "gross_profit", "expense": "net_income",
            "net_income": "net_income"}
_METRICS = {"revenue": "revenue", "cogs": "cogs", "gross_profit": "gross_profit", "opex": "expense",
            "net_profit": "net_income"}


@dataclass(frozen=True)
class _Span:
    kind: str
    first: str
    last: str
    label: str
    running: bool = False            # masih berjalan: belum bisa disandingkan dengan rentang yang sudah selesai

    @property
    def days(self) -> int:
        return (date.fromisoformat(self.last) - date.fromisoformat(self.first)).days + 1

    def as_dict(self) -> dict:
        return {"kind": self.kind, "label": self.label, "start": self.first, "end": self.last}


@dataclass(frozen=True)
class _Pair:
    """Dasar naik/turun: `base` = periode ini dalam rentang yang sebanding dengan `prev` (sen)."""
    base: dict
    prev: dict
    label: str
    note: Optional[str] = None       # terisi = kedua rentang tidak sebanding
    cogs_note: Optional[str] = None  # terisi = hanya HPP, laba kotor, dan laba bersih yang tidak sebanding

    def usable(self, field: str) -> bool:
        return self.note is None and not (self.cogs_note and field in _NEEDS_COGS)

    def delta(self, field: str) -> Optional[int]:
        return self.base[field] - self.prev[field] if self.usable(field) else None

    def pct(self, field: str) -> Optional[float]:
        return _pct(self.base[field], self.prev[field]) if self.usable(field) else None

    def as_dict(self) -> dict:
        return {"range_label": self.label, "comparable": self.note is None, "note": self.note,
                "cogs_comparable": self.cogs_note is None, "cogs_note": self.cogs_note}


def _pct(cur: int, prev: int) -> Optional[float]:
    return round((cur - prev) * 100 / abs(prev), 1) if prev else None


class _Reader:
    """Angka laba rugi per rentang dalam satu permintaan; rentang yang sama dibaca sekali."""

    def __init__(self, scope: Optional[LedgerScope]):
        self.scope = scope or LedgerScope()
        self._pl: dict[tuple[str, str], dict] = {}
        self._win: dict[str, CompareWindow] = {}

    async def pl(self, first: str, last: str) -> dict:
        if (first, last) not in self._pl:
            self._pl[(first, last)] = await profit_loss_between(first, last, scope=self.scope)
        return self._pl[(first, last)]

    async def window(self, kind: str) -> CompareWindow:
        if kind not in self._win:
            period = clock.period_now()
            self._win[kind] = await compare_window(period, clock.shift_period(period, _SHIFT[kind]),
                                                   outlet=self.scope.outlet_ids)
        return self._win[kind]

    async def span(self, kind: str) -> _Span:
        """Rentang satu jenis periode. MTD/QTD/YTD memuat seluruh jurnal s.d. akhir bulan berjalan, seperti Laba Rugi."""
        if kind not in PERIOD_KINDS:
            raise ValidationError(f"Jenis periode harus salah satu dari: {', '.join(PERIOD_KINDS)}")
        period = clock.period_now()
        year, month = int(period[:4]), int(period[5:])
        if kind in _SHIFT:
            w = await self.window(kind)
            return _Span(kind, w.prev_from, w.prev_to, w.previous_label)
        if kind == "last_month":
            before = clock.shift_period(period, -1)
            return _Span(kind, *clock.month_bounds(before), clock.period_label(before))
        first, last = clock.month_bounds(period)
        running = (await self.window("lmtd")).partial
        if kind == "qtd":
            quarter = (month - 1) // 3
            return _Span(kind, f"{year}-{quarter * 3 + 1:02d}-01", last, f"Q{quarter + 1} {year}", running)
        if kind == "ytd":
            return _Span(kind, f"{year}-01-01", last, f"{year} (YTD)", running)
        return _Span(kind, first, last, clock.period_label(period), running)

    async def pair(self, kind: str, other: str) -> _Pair:
        a, b = await self.span(kind), await self.span(other)
        total, prev = await self.pl(a.first, a.last), await self.pl(b.first, b.last)
        if kind == "mtd" and other in _SHIFT:
            w = await self.window(other)
            base = await self.pl(w.date_from, w.date_to)
            gap = None
            if w.comparable and prev["revenue"]:
                month = prev["cogs"] or (await self.pl(*clock.month_bounds(w.previous)))["cogs"]
                gap = cogs_gap_note(w, current=base["cogs"], current_month=total["cogs"], previous=prev["cogs"],
                                    previous_month=month)
            return _Pair(base, prev, w.label, None if w.comparable else w.note, gap)
        label, note, gap = f"{a.label} vs {b.label}", None, None
        if kind != other and (a.running or b.running or abs(a.days - b.days) > 3):
            note = (f"{a.label} dan {b.label} tidak sama panjang, jadi naik/turunnya tidak dihitung. "
                    "Untuk bulan berjalan, pilih LMTD atau YoY: rentang harinya sama.")
        elif bool(total["cogs"]) != bool(prev["cogs"]):
            gap = (f"HPP hanya tercatat di salah satu dari {label}, "
                   "jadi HPP, laba kotor, dan laba bersih tidak dibandingkan.")
        return _Pair(total, prev, label, note, gap)


def _breakdown(section: str, total: dict, pair: Optional[_Pair]) -> list[dict]:
    """Rincian per akun sebuah tahap (Σ akun = nilai tahapnya)."""
    def of(side: Optional[dict]) -> dict[str, dict]:
        return {k: a for k, a in (side or {}).get("accounts", {}).items() if a["section"] == section}

    cur, prev, base = of(total), of(pair.prev if pair else None), of(pair.base if pair else None)

    def amount(side: dict, k: str) -> int:
        return side[k]["amount"] if k in side else 0

    rows = [{"label": (cur.get(k) or prev[k])["name"], "period": rp(amount(cur, k)), "compare": rp(amount(prev, k)),
             "delta_pct": _pct(amount(base, k), amount(prev, k)) if pair and pair.usable(section) else None}
            for k in {*cur, *prev}]
    return sorted(rows, key=lambda r: (-r["period"], r["label"] or ""))


@cache_or_compute("profit_walk", ttl_sec=60)
async def compute_profit_walk(
    period_kind: str = "mtd",
    compare_kind: Optional[str] = "lmtd",
    scope: Optional[LedgerScope] = None,
) -> dict:
    """Tahap waterfall + pembanding. `scope` = konteks Brand/Toko (None = Group).

    `value`/`compare` = total periode & pembanding (kolom di Laba Rugi); `delta`/`delta_pct` = selisih dalam rentang yang
    sebanding (`compare.range_label`), None bila tidak sebanding. `delta` bertanda terhadap laba (beban naik = negatif)."""
    reader = _Reader(scope)
    span = await reader.span(period_kind)
    total = await reader.pl(span.first, span.last)
    pair = await reader.pair(period_kind, compare_kind) if compare_kind else None
    other = await reader.span(compare_kind) if compare_kind else None

    stages = []
    for label, field, sign, kind in _STAGES:
        delta = pair.delta(field) if pair else None
        stages.append({
            "label": label, "kind": kind, "value": rp(sign * total[field]), "running": rp(total[_RUNNING[field]]),
            "compare": rp(sign * pair.prev[field]) if pair else 0, "delta": rp(sign * delta) if delta is not None else None,
            "delta_pct": pair.pct(field) if pair else None,
            "breakdown": _breakdown(field, total, pair) if kind in ("positive", "negative") else [],
        })
    drivers = [{"label": s["label"], "delta": s["delta"], "abs_delta": abs(s["delta"]), "delta_pct": s["delta_pct"]}
               for s in stages if s["kind"] in ("positive", "negative") and s["delta"] is not None]
    drivers.sort(key=lambda x: x["abs_delta"], reverse=True)

    opname = await opname_note(span.first, span.last, scope=reader.scope)

    def margin(field: str) -> Optional[float]:      # M-030: HPP belum lengkap → margin 100% bukan angka sungguhan
        return round(total[field] * 100 / total["revenue"], 1) if total["revenue"] and opname["final"] else None

    return {
        "period": span.as_dict(),
        "compare": {**other.as_dict(), **pair.as_dict()} if pair else None,
        "opname": opname,
        "stages": stages,
        "summary": {
            "revenue": rp(total["revenue"]),
            "gross_profit": rp(total["gross_profit"]),
            "net_profit": rp(total["net_income"]),
            "compare_net_profit": rp(pair.prev["net_income"]) if pair else 0,
            "net_delta_pct": pair.pct("net_income") if pair else None,
            "gp_margin_pct": margin("gross_profit"),
            "net_margin_pct": margin("net_income"),
        },
        "top_drivers": drivers,
    }


@cache_or_compute("period_compare", ttl_sec=60)
async def compute_period_compare(
    metrics: list[str], period_kinds: list[str], scope: Optional[LedgerScope] = None,
) -> dict:
    """Matriks metrik × periode. `delta`/`delta_pct` tiap metrik = periode pertama vs kedua dalam rentang yang sebanding
    (`compare`), sama dengan Laba Rugi untuk MTD vs LMTD. `scope` = konteks Brand/Toko."""
    reader = _Reader(scope)
    kinds = list(dict.fromkeys(period_kinds))
    spans = {k: await reader.span(k) for k in kinds}
    pls = {k: await reader.pl(s.first, s.last) for k, s in spans.items()}
    pair = await reader.pair(*kinds[:2]) if len(kinds) > 1 else None
    rows = []
    for metric in metrics:
        if (field := _METRICS.get(metric)) is None:
            continue
        delta = pair.delta(field) if pair else None
        rows.append({"metric": metric, "values": {k: rp(pls[k][field]) for k in kinds},
                     "delta": rp(delta) if delta is not None else None, "delta_pct": pair.pct(field) if pair else None})
    return {
        "periods": [{**s.as_dict(), "opname": await opname_note(s.first, s.last, scope=reader.scope)} for s in spans.values()],
        "metrics": rows,
        "compare": {"kinds": kinds[:2], **pair.as_dict()} if pair else None,
    }
