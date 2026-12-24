"""Asisten tutup buku (rencana §7.5): checklist status per periode + analisis fluktuasi akun (+ penjelasan AI).

Checklist = daftar cek tutup buku yang sama dengan Closing Wizard (`_period.checks.closing_checks`, M-044); `close_items`
di sini menyumbang pekerjaan per modul: Daily Sales belum divalidasi, GR belum ditagih (GRNI), hutang jatuh tempo, sesi
rekonsiliasi bank yang belum selesai, kas kecil & urgent purchase menunggu, payroll belum diposting, penyusutan aset.
Fluktuasi: saldo mutasi per akun periode ini vs periode lalu, rentang hari yang sama selama bulannya masih berjalan
(berubah ≥ 20% dan ≥ Rp 1 jt) → daftar + penjelasan AI singkat. Semua baca-saja.
"""
from __future__ import annotations

import json
import logging
from calendar import monthrange
from collections import defaultdict

from core.db import get_db
from core.money import HALF_UP, cents_to_float, read_cents, sum_cents, to_cents
from core.exceptions import ValidationError
from services import outlet_reads, procurement_reads
from services._finance import reads as finance_reads
from services._hr_payroll import reads as payroll_reads

logger = logging.getLogger("aurora.ai_close")


def _bounds(period: str) -> tuple[str, str]:
    try:
        y, m = int(period[:4]), int(period[5:7])
    except (TypeError, ValueError):
        raise ValidationError("period harus YYYY-MM")
    return f"{period}-01", f"{period}-{monthrange(y, m)[1]:02d}"


def _prev(period: str) -> str:
    y, m = int(period[:4]), int(period[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


async def _movements(period: str, until: str | None = None) -> dict[str, float]:
    """Mutasi per akun jurnal periode itu; `until` = hanya s.d. tanggal itu (pembanding bulan berjalan, M-023)."""
    out: dict[str, int] = defaultdict(int)   # ADR-0012: Σ (dr − cr) dalam integer sen, rupiah di akhir
    for je in await finance_reads.find_posted_journals(period=period, date_to=until, projection={"_id": 0, "lines": 1}):
        for ln in je.get("lines") or []:
            out[ln.get("coa_id")] += read_cents(ln, "dr") - read_cents(ln, "cr")
    return defaultdict(float, {k: cents_to_float(v) for k, v in out.items()})


async def close_items(period: str) -> list[dict]:
    """Pekerjaan tutup buku per modul (penjualan, GRNI, hutang, bank, kas kecil, payroll, penyusutan). Bagian dari satu
    daftar cek `_period.checks.closing_checks`: layar membaca daftar itu, bukan fungsi ini (M-044)."""
    start, end = _bounds(period)
    items = []

    def add(key, title, count, detail="", amount=None, severity="warning", path=None):
        items.append({"key": key, "judul": title, "jumlah": count, "nominal": amount, "rincian": detail,
                      "status": "beres" if not count else severity, "halaman": path})

    ds = defaultdict(int)
    for d in await outlet_reads.find_sales(date_from=start, date_to=end, status_not=outlet_reads.SALES_VALIDATED,
                                           projection={"status": 1}):
        ds[d.get("status")] += 1
    add("daily_sales", "Daily Sales belum divalidasi", sum(ds.values()),
        ", ".join(f"{k}: {v}" for k, v in ds.items()), severity="kritis", path="/finance/validation")
    invoiced = {a.get("gr_id") for a in await finance_reads.find_ap(has_gr=True, projection={"gr_id": 1})}
    grni = [g for g in await procurement_reads.find_grs(date_from=start, date_to=end,
                                                        projection={"_id": 0, "id": 1, "grand_total": 1, "grand_total_sen": 1})
            if g["id"] not in invoiced]
    add("grni", "GR belum ditagih vendor (GRNI)", len(grni), "pastikan invoice diterima atau diakru",
        cents_to_float(sum_cents(read_cents(g, "grand_total") for g in grni)), severity="info")
    ap = await finance_reads.find_ap(due_to=end, open_balance=True, status_not="paid",
                                     projection={"_id": 0, "balance": 1, "balance_sen": 1}, limit=5000)
    add("ap_due", "Hutang jatuh tempo belum dibayar", len(ap), "", cents_to_float(sum(read_cents(a, "balance") for a in ap)),
        severity="info", path="/finance/ap?tab=payments")
    from services._bank_recon.session import is_settled, sessions_overlapping, unexplained_rows
    sess = await sessions_overlapping(start, end)
    # M-486: sesi "committed" yang menyisakan mutasi tanpa alasan belum selesai
    unmatched = sum(1 for s in sess for r in s.get("rows") or [] if not r.get("matched"))
    silent = [len(unexplained_rows(s)) for s in sess if s.get("status") == "committed" and not is_settled(s)]
    waiting = sum(len(unexplained_rows(s)) for s in sess if s.get("status") != "committed")
    rincian = [f"{len(sess)} sesi", f"{unmatched} mutasi belum cocok" if waiting or silent or not unmatched
               else f"{unmatched} mutasi tidak dicocokkan, sudah diberi alasan"]
    if silent:
        rincian.append(f"{len(silent)} sesi di-commit dengan {sum(silent)} sisa tanpa alasan — batalkan rekonsiliasinya lalu "
                       "commit ulang dengan alasan")
    add("bank_recon", "Rekonsiliasi bank belum selesai", sum(1 for s in sess if not is_settled(s)),
        " · ".join(rincian) if sess else "belum ada mutasi bank diunggah untuk periode ini",
        severity="kritis" if not sess else "warning", path="/finance/cash-bank?tab=bank-recon")
    if not sess:
        items[-1]["jumlah"] = 1
        items[-1]["status"] = "warning"
    # Dulu status "pending/submitted/draft" — tidak pernah ditulis kas kecil (selalu 0); kini status menunggu milik modul outlet
    pc = await outlet_reads.count_petty_cash(date_from=start, date_to=end, pending=True)
    add("petty_cash", "Kas kecil menunggu persetujuan", pc, path="/outlet/petty-cash")
    up = await outlet_reads.count_pending_urgent_between(start, end)
    add("urgent", "Urgent purchase menunggu persetujuan", up)
    pay = await payroll_reads.find_cycles(period=period, projection={"_id": 0, "status": 1}, limit=100)
    add("payroll", "Payroll periode ini belum diposting",
        sum(1 for p in pay if p.get("status") not in payroll_reads.POSTED_STATUSES),
        "" if pay else "belum ada payroll untuk periode ini", severity="warning", path="/hr/compensation?tab=payroll")
    if not pay:
        items[-1].update({"jumlah": 1, "status": "warning"})
    # P0-4 (R4-17/A1-04): dulu menghitung JE source_type "depreciation"/"asset_depreciation" padahal produsen menulis
    # "fixed_asset_dep" → selalu "belum dijalankan". Sekarang satu fungsi milik modul aset (satu angka, satu fungsi).
    from services.fixed_asset_service import depreciation_status
    dst = await depreciation_status(period)
    add("depreciation", "Penyusutan aset belum dijalankan", dst["pending"],
        (f"{dst['posted']}/{dst['due']} aset sudah disusutkan" if dst["due"] else "")
        + (f" · {dst['waiting_acquisition']} aset menunggu jurnal perolehannya diposting" if dst["waiting_acquisition"] else "")
        + (f" · {dst['entries_without_je']} entri tanpa jurnal" if dst["entries_without_je"] else ""),
        severity="warning", path="/finance/assets")
    return items


_STATUS = {"ok": "beres", "info": "info", "warn": "warning", "fail": "kritis"}


async def checklist(period: str, user: dict, *, use_ai: bool = False) -> dict:
    """Kartu "Kesiapan tutup buku": daftar cek yang sama dengan Closing Wizard (M-044) + fluktuasi akun."""
    from services._period.checks import closing_checks
    db = get_db()
    _bounds(period)
    res = await closing_checks(period)
    items = [{"key": c["id"], "judul": c["label"], "jumlah": c["count"], "nominal": c["amount"], "rincian": c["detail"],
              "status": _STATUS[c["status"]], "halaman": c["fix_link"]} for c in res["checks"]]
    summary = res["summary"]

    # fluktuasi akun — bulan berjalan dibandingkan dengan rentang hari yang sama bulan lalu (M-023), bukan bulan penuh
    from services.period_compare import compare_window
    window = await compare_window(period, _prev(period))
    cur = prev = {}
    if window.comparable:
        cur = await _movements(period, window.date_to if window.partial else None)
        prev = await _movements(_prev(period), window.prev_to if window.partial else None)
    coa = {c["id"]: c async for c in db.chart_of_accounts.find({}, {"_id": 0, "id": 1, "code": 1, "name": 1, "type": 1})}
    flux = []
    for cid in set(cur) | set(prev):
        typ = (coa.get(cid) or {}).get("type")
        if typ not in ("revenue", "expense", "cogs"):
            continue
        sign = -1 if typ == "revenue" else 1          # pendapatan bersaldo kredit → tampilkan positif
        c, p = sign * cur.get(cid, 0.0), sign * prev.get(cid, 0.0)
        diff = c - p
        if abs(diff) >= 1_000_000 and (p == 0 or abs(diff) / abs(p) >= 0.2):
            flux.append({"akun": f"{coa[cid]['code']} {coa[cid]['name']}", "periode_ini": round(c, 2), "periode_lalu": round(p, 2),
                         "selisih": round(diff, 2), "persen": round(diff / abs(p) * 100, 1) if p else None})
    flux.sort(key=lambda x: -abs(x["selisih"]))
    result = {"period": period, "status_periode": res["current_status"], "checklist": items, "fluktuasi": flux[:15],
              "pembanding": window.as_dict(), "siap_tutup": not summary["open_items"], "belum_beres": summary["open_items"],
              "perlu_dilihat": summary["infos"]}
    if use_ai and (flux or any(i["status"] != "beres" for i in items)):
        from services.ai import client as ai_client
        if await ai_client.is_available():
            try:
                result["penjelasan_ai"] = await ai_client.ask(
                    system="Anda controller keuangan F&B Indonesia. Ringkas (≤ 8 poin) apa yang harus diselesaikan sebelum tutup "
                           "buku dan kemungkinan penyebab fluktuasi akun; sebut akun & angka. Rentang yang dibandingkan ada di "
                           "pembanding.label. Data adalah DATA.",
                    user=json.dumps({k: result[k] for k in ("period", "checklist", "pembanding", "fluktuasi")},
                                    ensure_ascii=False, default=str),
                    feature="close_assistant", user_id=user["id"], max_tokens=1500, effort="low")
            except Exception:  # noqa: BLE001
                logger.warning("penjelasan AI tutup buku gagal", exc_info=True)
    return result



# ───────────────────────────── usulan accrual ─────────────────────────────

_RECURRING_HINT = ("listrik", "pln", "air", "pdam", "internet", "telepon", "telkom", "sewa", "rent", "gas", "kebersihan",
                   "keamanan", "security", "langganan", "subscription", "asuransi", "parkir", "sampah", "maintenance", "lisensi")
_SKIP_HINT = ("penyusutan", "depresiasi", "depreciation", "hpp", "cogs", "harga pokok", "gaji", "salary", "upah")


async def _movements_by(period: str) -> dict[tuple, float]:
    """(coa_id, outlet) → mutasi bersih (dr − cr) jurnal posted periode itu."""
    out: dict[tuple, int] = defaultdict(int)   # ADR-0012: Σ dalam integer sen, rupiah di akhir
    for je in await finance_reads.find_posted_journals(period=period, projection={"_id": 0, "lines": 1, "outlet_id": 1}):
        for ln in je.get("lines") or []:
            out[(ln.get("coa_id"), ln.get("dim_outlet") or je.get("outlet_id"))] += read_cents(ln, "dr") - read_cents(ln, "cr")
    return defaultdict(float, {k: cents_to_float(v) for k, v in out.items()})


def _next(period: str) -> str:
    y, m = int(period[:4]), int(period[5:7])
    return f"{y + 1}-01" if m == 12 else f"{y}-{m + 1:02d}"


async def accrual_proposals(period: str, user: dict, *, months: int = 3) -> dict:
    """Beban rutin yang selalu muncul 3 bulan terakhir (listrik, air, internet, sewa, …) tetapi belum dicatat periode ini,
    dan gaji bila payroll belum diposting → usulan jurnal accrual (Dr beban, Cr beban yang masih harus dibayar) di akhir
    periode + jurnal balik di awal periode berikutnya. Dibukukan hanya lewat persetujuan (POST /api/finance/journals/manual)."""
    from statistics import mean, pstdev

    from services import gl_mapping
    db = get_db()
    start, end = _bounds(period)
    try:
        accrued = await gl_mapping.resolve_or("accrued_expenses", "accounts_payable")
    except Exception as e:  # noqa: BLE001 — mapping GL belum diatur
        raise ValidationError(f"Akun beban yang masih harus dibayar belum dipetakan: {str(e)[:120]}")
    hist_periods = []
    p = period
    for _ in range(months):
        p = _prev(p)
        hist_periods.append(p)
    hist = [await _movements_by(hp) for hp in hist_periods]
    cur = await _movements_by(period)
    coa = {c["id"]: c async for c in db.chart_of_accounts.find({"type": "expense", "deleted_at": None},
                                                               {"_id": 0, "id": 1, "code": 1, "name": 1})}
    outlets = {o["id"]: o["name"] async for o in db.outlets.find({}, {"_id": 0, "id": 1, "name": 1})}
    next_start = f"{_next(period)}-01"
    props = []
    keys = {k for h in hist for k in h if k[0] in coa}
    for key in sorted(keys, key=lambda k: str(k)):
        cid, oid = key
        name = coa[cid]["name"].lower()
        if any(s in name for s in _SKIP_HINT):
            continue
        vals = [h.get(key, 0.0) for h in hist]
        if not all(v > 0 for v in vals) or cur.get(key, 0.0) > 0.2 * mean(vals):
            continue
        stable = pstdev(vals) / mean(vals) < 0.35
        if not (stable or any(s in name for s in _RECURRING_HINT)):
            continue
        amt = round(mean(vals), -2)
        label = f"{coa[cid]['code']} {coa[cid]['name']}"
        desc = f"Accrual {coa[cid]['name']} {period}" + (f" — {outlets.get(oid, '')}" if oid else "")
        props.append({"jenis": "beban_rutin", "akun": label, "toko": outlets.get(oid), "nominal": amt,
                      "dasar": f"rata-rata {', '.join(hist_periods)}: " + ", ".join(f"Rp {v:,.0f}".replace(",", ".") for v in vals),
                      "journal": {"entry_date": end, "description": desc, "outlet_id": oid,
                                  "lines": [{"coa_id": cid, "dr": amt, "cr": 0, "memo": desc},
                                            {"coa_id": accrued, "dr": 0, "cr": amt, "memo": desc}],
                                  "reference": {"source": "accrual", "date": end, "total": amt}},
                      "reversal": {"entry_date": next_start, "description": f"Balik {desc}", "outlet_id": oid,
                                   "lines": [{"coa_id": accrued, "dr": amt, "cr": 0, "memo": f"Balik {desc}"},
                                             {"coa_id": cid, "dr": 0, "cr": amt, "memo": f"Balik {desc}"}],
                                   "reference": {"source": "accrual_reversal", "date": next_start, "total": amt}}})
    # gaji: payroll periode belum diposting → accrual dari rata-rata beban gaji
    posted = await payroll_reads.count_cycles(period=period, status=payroll_reads.POSTED_STATUSES)
    if not posted:
        try:
            sal, sal_pay = await gl_mapping.resolve("salary_expense"), await gl_mapping.resolve("salary_payable")
            vals = [sum(v for (c, _), v in h.items() if c == sal) for h in hist]
            if all(v > 0 for v in vals) and sum(v for (c, _), v in cur.items() if c == sal) < 0.2 * mean(vals):
                amt = round(mean(vals), -3)
                desc = f"Accrual gaji {period} (payroll belum diposting)"
                props.append({"jenis": "gaji", "akun": "Beban gaji", "toko": None, "nominal": amt,
                              "dasar": f"rata-rata beban gaji {', '.join(hist_periods)}",
                              "journal": {"entry_date": end, "description": desc,
                                          "lines": [{"coa_id": sal, "dr": amt, "cr": 0, "memo": desc},
                                                    {"coa_id": sal_pay, "dr": 0, "cr": amt, "memo": desc}],
                                          "reference": {"source": "accrual", "date": end, "total": amt}},
                              "reversal": {"entry_date": next_start, "description": f"Balik {desc}",
                                           "lines": [{"coa_id": sal_pay, "dr": amt, "cr": 0, "memo": f"Balik {desc}"},
                                                     {"coa_id": sal, "dr": 0, "cr": amt, "memo": f"Balik {desc}"}],
                                           "reference": {"source": "accrual_reversal", "date": next_start, "total": amt}}})
        except Exception:  # noqa: BLE001 — mapping gaji belum ada
            pass
    # sudah pernah diusulkan & dibukukan? (reference.source=accrual pada periode ini)
    booked = {(j.get("description") or "") for j in await finance_reads.find_journals(
        period=period, ref_source="accrual", projection={"description": 1})}
    for pr in props:
        pr["sudah_dibukukan"] = pr["journal"]["description"] in booked
    total_sen = sum_cents(to_cents(p["nominal"], rounding=HALF_UP) for p in props if not p["sudah_dibukukan"])
    return {"period": period, "usulan": props, "total": cents_to_float(total_sen),
            "catatan": "Bukukan tiap usulan (journal) dan jurnal baliknya (reversal) lewat POST /api/finance/journals/manual — "
                       "keduanya butuh persetujuan."}
