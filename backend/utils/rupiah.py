"""Nominal rupiah untuk kalimat, PDF, dan pesan: "Rp 1.250.000", "Rp 1.250.000,50" (titik = ribuan, koma = desimal)."""


def rp(amount, decimals: int = 0) -> str:
    """`amount` rupiah (bukan sen). Minus ditulis di depan: "-Rp 5.000"."""
    text = f"{abs(amount or 0):,.{decimals}f}".translate(str.maketrans(",.", ".,"))
    minus = "-" if (amount or 0) < 0 and text.strip("0,.") else ""
    return f"{minus}Rp {text}"
