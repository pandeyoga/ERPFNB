"""Angka untuk kalimat, PDF, dan pesan (titik = ribuan, koma = desimal): `rp` "Rp 1.250.000,50", `angka` "88,6",
`persen` "+6,57%". Layar memakai padanannya di `frontend/src/lib/format.js`."""


def rp(amount, decimals: int = 0) -> str:
    """`amount` rupiah (bukan sen). Minus ditulis di depan: "-Rp 5.000"."""
    text = f"{abs(amount or 0):,.{decimals}f}".translate(str.maketrans(",.", ".,"))
    minus = "-" if (amount or 0) < 0 and text.strip("0,.") else ""
    return f"{minus}Rp {text}"


def angka(value, decimals: int = 1) -> str:
    """Angka pecahan tanpa nol berlebih: 88.64 → "88,6", 12.0 → "12", None → "-"."""
    if value is None:
        return "-"
    text = f"{abs(round(float(value), decimals)):,.{decimals}f}"
    text = (text.rstrip("0").rstrip(".") if "." in text else text).translate(str.maketrans(",.", ".,"))
    return f"-{text}" if round(float(value), decimals) < 0 else text


def persen(value, decimals: int = 1, *, sign: bool = False) -> str:
    """`value` sudah dalam persen: 88.9 → "88,9%"; `sign` = perubahan/selisih: 6.57 → "+6,6%"."""
    text = angka(value, decimals)
    return "-" if value is None else f"{'+' if sign and round(float(value), decimals) > 0 else ''}{text}%"
