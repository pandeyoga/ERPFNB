"""Detektor aturan kontras & angka desimal `scripts/ux_audit.py` (DESIGN_SYSTEM §7–§8, W2: 9 terang / 30 gelap elemen di bawah WCAG AA).

Tanpa jaringan/DB: memuat skrip audit dari root repo dan memeriksa tiap aturan dengan potongan JSX — pola salah
terdeteksi, pola yang benar (token, -700 + dark:-400, tint + -900, wadah ikon, `ds-ok`) tidak.
"""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def ux():
    spec = importlib.util.spec_from_file_location("ux_audit_mod", ROOT / "scripts" / "ux_audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rules(ux, src: str) -> list[str]:
    return [r for _sev, r, _msg in ux.design_rules("frontend/src/portals/x/Contoh.jsx", src)]


@pytest.mark.parametrize("src, rule", [
    ('<span className="text-red-700">Gagal</span>', "ds.contrast-dark"),
    ('<td className="font-medium text-emerald-800">Lunas</td>', "ds.contrast-dark"),
    ('<p className="text-xs text-muted-foreground/60">·</p>', "ds.contrast-dim"),
    ('<span className="text-foreground/40">•</span>', "ds.contrast-dim"),
    ('<span className="bg-amber-500 text-white text-xs rounded-full px-1">3</span>', "ds.contrast-solid"),
    ('<div className="bg-emerald-400 text-white">80%</div>', "ds.contrast-solid"),
    ('<span className="bg-green-600 text-white text-sm">OK</span>', "ds.contrast-solid"),
    ('<span style={{ color: BUCKET_COLORS[bk] }}>KDO</span>', "ds.inline-color"),
    ('<div className="text-lg"\n  style={{ color: req.bucket === "combined" ? "#0ea5e9" : c }}>Rp 1</div>', "ds.inline-color"),
    ('<span className="text-xs" style={{ background: t.bg, color: t.color, border: `1px solid ${t.color}30` }}>Gold</span>',
     "ds.inline-color"),
])
def test_pola_kontras_salah_terdeteksi(ux, src, rule):
    assert rule in rules(ux, src)


@pytest.mark.parametrize("src", [
    '<span className="text-red-700 dark:text-red-400">Gagal</span>',
    '<td className="bg-amber-500/20 text-amber-900 dark:text-amber-100">12</td>',
    '<span className="bg-yellow-400 text-yellow-900 text-xs rounded-full">PIN</span>',   # latar solid sama di 2 tema
    '<p className="text-xs text-muted-foreground">·</p>',
    '<span className="text-foreground/80">teks</span>',                       # ≥ 4.5:1
    '<Inbox className="h-6 w-6 text-foreground/60" />',                         # ikon: cukup 3:1
    '<span className="bg-amber-700 text-white rounded-full">3</span>',
    '<span className="bg-destructive text-destructive-foreground">3</span>',
    '<div className="bg-red-500/80 text-white h-4 w-4"><X /></div>',             # alfa → tidak dinilai, ikon
    '<Crown className="h-4 w-4" style={{ color: tier.color }} />',              # komponen ikon
    '<div className="h-9 w-9 rounded flex" style={{ background: a, color: b }}><Icon className="h-4 w-4" /></div>',
    '<div className="h-10 w-10 text-sm" style={{ backgroundColor: c, color: readableOn(c) }}>AB</div>',
    '{/* ds-ok: pratinjau meniru halaman publik */}\n<p className="text-sm" style={{ color: brandColor }}>Rp 1</p>',
    '<span className="h-2 w-2 rounded-full" style={{ backgroundColor: BUCKET_COLORS[bk] }} />',
])
def test_pola_benar_tidak_ditandai(ux, src):
    found = [r for r in rules(ux, src) if r.startswith(("ds.contrast", "ds.inline-color"))]
    assert found == [], (src, found)


def test_seluruh_frontend_bersih_dari_aturan_kontras(ux):
    """Penjaga regresi: aturan baru ERROR → frontend saat ini 0 temuan (sama dengan `ux_audit.py --strict`)."""
    bad = []
    for f in ux.collect_files(None):
        text = f.read_text(encoding="utf-8", errors="ignore")
        rel = str(f.relative_to(ux.ROOT))
        bad += [(rel, m) for sev, r, m in ux.design_rules(rel, text)
                if sev == "ERROR" and r.startswith(("ds.contrast", "ds.inline-color"))]
    assert bad == []


# ─────────────────────────── angka pecahan: koma, bukan titik ───────────────────────────

@pytest.mark.parametrize("src", [
    "<span>{row.pct.toFixed(1)}%</span>",
    "<b>{(c.score * 100).toFixed(0)}%</b>",
    "const label = `${(v / 1_000_000).toFixed(1)}M`;",
    "<div>{Number(row.variance_pct).toFixed(1).replace('.', ',')}%</div>",
    'value={`${data.delta_pct >= 0 ? "+" : ""}${data.delta_pct}%`}',
    "<div>Food cost {cost.food_cost_pct}%</div>",
    "render: (r) => `${r.avg_lead_days} hari`",
    "<p>cukup {position.days_runway} hari</p>",
    "<td>{ln.qty_received} {ln.unit}</td>",
    "<span>score {v.score}</span>",
    '<b>{r.composite_score ?? "-"}</b>',
])
def test_titik_desimal_terdeteksi(ux, src):
    assert "ds.decimal-point" in rules(ux, src)


@pytest.mark.parametrize("src", [
    "<span>{fmtPct(row.pct)}</span>",
    "<span>{fmtPctChange(data.delta_pct)} dari {fmtNumber(days_runway, 1)} hari</span>",
    "<div style={{ width: `${pct.toFixed(1)}%` }} />",                      # CSS: titik memang wajib
    "<div style={{ width: `${Math.min(100, o.share_pct).toFixed(1)}%` }} />",
    "const x = Number((v * 100).toFixed(4));",                              # pembulatan, bukan tampilan
    "{/* ds-ok: koordinat SVG */}\nconst d = `M${x.toFixed(1)}`;",
    "<span>{count}% selesai, {days} hari</span>",
    "<QtyInput value={l.qty} onValueChange={(qty) => set({ qty })} />",
    "<td>{fmtQty(ln.qty)} {ln.unit}</td>",
])
def test_koma_desimal_dan_angka_mesin_tidak_ditandai(ux, src):
    assert "ds.decimal-point" not in rules(ux, src), src


def test_seluruh_layar_dan_pesan_server_memakai_koma_desimal(ux):
    """Satu pembantu: `lib/format` (fmtNumber/fmtPct/fmtPctChange) di layar, `utils/rupiah` (angka/persen) di pesan server."""
    src = ROOT / "frontend" / "src"
    bad = [f"{f.relative_to(src)}: {msg}" for ext in ("*.jsx", "*.js") for f in sorted(src.rglob(ext))
           if "__tests__" not in f.parts and f.name != "format.js" for msg in ux.decimal_findings(f.read_text(encoding="utf-8"))]
    text = re.compile(r":[+,]*\.[1-9][f%]\}(?:%| ?(?:hari|jam)\b)")
    for part in ("services", "routers"):
        bad += [f"{f.name}:{n}" for f in sorted((ROOT / "backend" / part).rglob("*.py"))
                if not f.name.startswith("reports_excel_")            # sel berkas Excel, bukan kalimat
                for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1) if text.search(line)]
    assert bad == []


def test_pembantu_angka_server():
    from utils.rupiah import angka, persen
    assert [angka(v) for v in (88.64, 12.0, 1234.5, -0.04, None)] == ["88,6", "12", "1.234,5", "0", "-"]
    assert [persen(6.57, 2, sign=True), persen(-3.21, sign=True), persen(88.9), persen(0, sign=True), persen(None)] == [
        "+6,57%", "-3,2%", "88,9%", "0%", "-"]
